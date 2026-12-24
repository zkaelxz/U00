"""The chapter check's cycle and scheduler: runs sources.chapter_check over every tracked series as a background job, then auto-imports or saves what it found."""

import threading
import time

import background_jobs
from jobs import job_launch
import db
from lib.errors import ConflictError
from engine_backends.shared import redact_for_storage

from sources import chapter_check, chapter_order, extension_marker, pipeline, registry, store
from sources.models import FailureReason, SourceError

CHECK_JOB_ID = "sources_chapter_check"
# A cycle's claim expires after this long, so a process that died
# mid-cycle doesn't block checks forever. Well above a paced cycle's length.
CYCLE_LEASE_SECONDS = 2 * 3600
_scheduler_started = False
_scheduler_lock = threading.Lock()
_scheduler_stop = threading.Event()   # set by stop_scheduler (app shutdown)


def _note_error(summary: dict, row: dict, message: str) -> None:
    """Records a series' error under its title; the clients show the summary's keys as is, so a
    title another followed series already used gains its source (then id) instead of
    overwriting that series' error. `error_series` says whose each key is, for the per-viewer cut."""
    errors, owners = summary["errors"], summary.setdefault("error_series", {})
    me = [row["source"], row["series_id"]]
    for key in (row["title"], f"{row['title']} ({row['source']})",
                f"{row['title']} ({row['source']} {row['series_id']})"):
        if key not in errors or owners.get(key) == me:
            break
    errors[key] = message
    owners[key] = me


def run_check_cycle(job_id: str | None = None, adapter_factory=None, scheduled: bool = False,
                    allow_browser: bool = True) -> dict:
    """One pass over every tracked series. `adapter_factory(name)` is
    injectable for tests; defaults to the registry.

    Safe to run from two processes that each run a scheduler: the cycle
    is claimed first (store.claim_check_cycle), and a cycle that can't
    claim returns {"skipped": True, ...} without checking anything. A
    `scheduled` cycle checks only the series that are due, read after the
    claim, so what another process just checked is left alone.

    `allow_browser=False` (a manual check from another device) keeps every
    adapter from launching a browser on this PC; scheduled cycles are local."""
    token = store.claim_check_cycle(time.time(), CYCLE_LEASE_SECONDS)
    if token is None:
        summary = {"checked": 0, "new": 0, "errors": {}, "queued": [], "skipped": True}
        if job_id:
            background_jobs.set_result(job_id, summary)
        return summary
    try:
        rows = due_series() if scheduled else store.list_tracked_series()
        return _run_claimed_cycle(rows, job_id, adapter_factory, allow_browser)
    finally:
        store.release_check_cycle(token)


# One generic text for every skipped auto-import: several people can track
# one series, so it must not say whether the drama was deleted, went
# private or its linker lost access.
LINK_UNAVAILABLE = "Auto-import skipped: the linked drama is not available."
BUSY_IMPORT = ("Auto-import skipped: another job is running for this title; the new chapters "
               "wait in the retry list.")
CHECK_FIRST = "Auto-import skipped {n} chapter(s) that need a look first; they wait in the retry list."
MEMBER_NO_BROWSER = ("{source} needs the PC owner's browser, which Baihe never uses for a series "
                     "a member linked or saves. Import or save these chapters at the PC instead.")


def _link_owner_can_edit(row) -> bool:
    """The cycle has no request principal, so a link made by a user imports
    only while that user could still make it: a drama shared at link time
    may since have gone private, the user been removed or lost the
    sources.import permission the link needed. A NULL owner
    (auth off / the PC owner made the link) imports as before."""
    uid = row.get("linked_by_user_id")
    if uid is None:
        return True
    from services import auth_service, ownership_service
    principal = auth_service.member_principal(uid)
    return (principal is not None and "sources.import" in principal["permissions"]
            and ownership_service.can_edit_drama(principal, row["drama_id"]))


def _wants_import(row) -> bool:
    """Whether a series' new chapters go into its title by themselves."""
    # A series' own choice wins over the global switch, so a series added from Browse downloads
    # even while the global switch is off; None means it never made one.
    auto = row["auto_import"]
    return bool(row["drama_id"]) and bool(store.get_setting("auto_queue_new_chapters") if auto is None else auto)


def _import_target(row) -> int | None:
    """The title a series' new chapters are imported into; None when they are only announced."""
    ok = _wants_import(row) and db.get_drama(row["drama_id"]) is not None and _link_owner_can_edit(row)
    return row["drama_id"] if ok else None


def _run_claimed_cycle(rows, job_id, adapter_factory, allow_browser: bool = True) -> dict:
    factory = adapter_factory or (lambda name: registry.get_adapter(name))
    extension_only = extension_marker.marked_sources()
    # by_series: [source, series_id, new] per checked series, so each viewer's view of the
    # result can be cut down to the series they track (it never leaves the server).
    summary = {"checked": 0, "new": 0, "errors": {}, "queued": [], "saved": [], "by_series": []}
    cancelled = False
    for i, listed in enumerate(rows, start=1):
        if job_id:
            if background_jobs.is_cancel_requested(job_id):
                _put_off(rows[i - 1:])
                cancelled = True
                break
            background_jobs.update_progress(job_id, (i - 1) / max(len(rows), 1),
                                            "Checking tracked series")
        # Every site is paced, so a cycle can take long enough for the person to change what they follow.
        row = store.tracked_series_row(listed["source"], listed["series_id"])
        if row is None:
            continue
        if row["source"] in registry.REMOVED_SOURCES:
            _note_error(summary, row, registry.SOURCE_REMOVED)
            store.mark_checked(row["source"], row["series_id"], error=registry.SOURCE_REMOVED, failed=True)
            continue
        if not registry.is_enabled(row["source"]):
            continue
        if row["source"] in extension_only:
            # Not a failure and not a check: the person reads these through the extension.
            summary.setdefault("extension_only", []).append(row["title"])
            continue
        _check_one(row, factory, allow_browser, summary)
    schedule_unscheduled()
    if job_id:
        background_jobs.set_result(job_id, summary)
        if cancelled:
            raise background_jobs.JobCancelled(job_id)
    return summary


def _check_one(row, factory, allow_browser: bool, summary: dict) -> None:
    """Checks one series, then saves and imports what is new. The site can take minutes to read or
    save from, so each step goes by the series as it is then: it may have been relinked, switched
    off or untracked meanwhile."""
    source, series_id = row["source"], row["series_id"]
    waiting_in = None

    def import_into(now):
        nonlocal waiting_in
        waiting_in = _import_target(now)
        return waiting_in

    try:
        adapter = factory(source)
        adapter.allow_browser = allow_browser
        if (getattr(adapter, "chapter_ids_are_places", False)
                and background_jobs.is_running(pipeline.import_job_id(row["drama_id"] or 0))):
            # The import marks its chapters by the numbers it started with, and a check can change those.
            return
        # The title gets the chapters in this order, and a site may list the newest first.
        new = chapter_order.reading_order(adapter, chapter_check.check_series(adapter, row, import_into))
    except SourceError as e:
        _note_error(summary, row, f"{e.reason.value}: {e}")
        # A check asked for from away never reached a site that needs the browser: no failed read.
        store.mark_checked(source, series_id, error=redact_for_storage(str(e))[:300],
                           failed=allow_browser or e.reason != FailureReason.JAVASCRIPT_REQUIRED)
        return
    except Exception as e:
        _note_error(summary, row, f"{type(e).__name__}: {e}")
        store.mark_checked(source, series_id, error=redact_for_storage(str(e))[:300], failed=True)
        return
    row = store.tracked_series_row(source, series_id)
    if row is None:
        return
    summary["checked"] += 1
    summary["new"] += len(new)
    summary["by_series"].append([source, series_id, len(new)])
    if row["save_cbz"]:
        _save_new(adapter, row, new, summary, _withheld(adapter, row, allow_browser))
        row = store.tracked_series_row(source, series_id)
    if new and row is not None:
        _import_new(adapter, row, new, waiting_in, summary, _withheld(adapter, row, allow_browser))


def _withheld(adapter, row, allow_browser: bool) -> str | None:
    """Sets whether the adapter may use the browser for a series' pages; returns why it can't read them
    at all, None when it can."""
    # The browser's signed-in profile is the PC owner's. Pages and audio
    # fetched for a series a member tracked, linked or saves are read as
    # an anonymous visitor, so the owner's sign-in never reaches them.
    adapter.allow_browser = (allow_browser and row["linked_by_user_id"] is None
                             and row["save_cbz_by_user_id"] is None)
    # A source that reads nothing without the browser would fail each
    # chapter with its own text, which blames a request not from this PC.
    if allow_browser and not adapter.allow_browser and adapter.needs_browser:
        return MEMBER_NO_BROWSER.format(source=adapter.display_name or row["source"])
    return None


def _import_new(adapter, row, new, waiting_in, summary, withheld) -> None:
    """Starts importing a series' new chapters. They have been in the retry list of the title
    `waiting_in` since they were found (None: the series imported nothing then), and leave it one by one
    as they are imported; whatever stops that, they still wait there."""
    source, series_id = row["source"], row["series_id"]
    title = _import_target(row)
    if waiting_in is not None and title != waiting_in:
        store.move_waiting(source, series_id, [c.chapter_id for c in new], waiting_in, title)

    def skipped(message):
        _note_error(summary, row, message)
        store.mark_checked(source, series_id, error=message[:300])

    if title is None:
        if _wants_import(row):
            skipped(LINK_UNAVAILABLE)
        return
    if waiting_in is None:
        return
    imported = store.imported_chapter_ids(source, series_id, title)
    # What may already be in the title, whole or in part, is never imported without a look at it.
    held = {r["chapter_id"] for r in store.import_retry_rows(source, series_id, title)
            if r["status"] not in store.RETRY_STATUSES}
    ready = [c for c in new if c.chapter_id not in imported and c.chapter_id not in held]
    held &= {c.chapter_id for c in new}
    if held:
        skipped(CHECK_FIRST.format(n=len(held)))
    if not ready:
        return
    error = f"Auto-import skipped: {withheld}" if withheld else ""
    if not error:
        try:
            if not pipeline.start_import(source, series_id, ready, title, series_url=row["url"] or "",
                                         allow_browser=adapter.allow_browser):
                error = BUSY_IMPORT
        except ConflictError as e:
            # The drama is being deleted or cleaned up right now.
            error = redact_for_storage(str(e))[:300]
    if not error:
        summary["queued"].append(row["title"])
        return
    store.record_import_retry(source, series_id, title, [
        (c.chapter_id, redact_for_storage(c.title or ""), "not_attempted", withheld or error) for c in ready])
    skipped(error)


def _save_new(adapter, row, new, summary, withheld=None):
    """Saves a series' new chapters as CBZ files, plus the ones an earlier
    check failed to save: a chapter is in `save_pending` from the moment the check finds it
    until it is saved (or the site no longer lists it). One that keeps failing rests
    between tries (chapter_check.resting). A failure is reported in
    the summary like a check error; the chapters stay announced either way.
    `withheld`: why nothing can be saved this check (kept pending)."""
    from services.sources_save_service import save_series_chapters, settle_owed
    source, series_id, saved_for = row["source"], row["series_id"], row["save_cbz_by_user_id"]
    # `new` as well: the stored list is capped.
    ids = list(dict.fromkeys(store.save_pending_ids(row) + [str(c.chapter_id) for c in new]))
    if not ids:
        return
    if withheld:
        _note_error(summary, row, f"Saving as CBZ: {withheld}")
        return
    now = time.time()
    rests = {r["chapter_id"] for r in store.import_retry_rows(source, series_id, store.CBZ_SAVES)
             if chapter_check.resting(r["attempts"], r["last_attempt"], now)}
    due = [c for c in ids if c not in rests]
    if not due:
        return
    try:
        rows, _ = save_series_chapters(adapter, source, series_id, due, owner_user_id=saved_for)
    except Exception as e:
        # No chapter was opened, so this counts against none of them: they may be fine.
        _note_error(summary, row, f"Saving as CBZ: {redact_for_storage(str(e))[:300]}")
        return
    settle_owed(source, series_id, saved_for, rows)
    if any(r["outcome"] == "saved" for r in rows):
        summary["saved"].append(row["title"])
    failed = [r for r in rows if r["outcome"] in ("failed", "not_attempted")]
    if failed:
        _note_error(summary, row, (f"Saving as CBZ: {len(failed)} chapter(s) not saved, "
                                   f"a later check tries again ({failed[0].get('error') or 'failed'})"))


def _interval_seconds() -> float:
    return float(store.get_setting("check_interval_hours") or 0) * 3600


def schedule_unscheduled(now: float | None = None) -> None:
    """Gives every series without a next check one; none while checks are off."""
    floor = _interval_seconds()
    if floor <= 0:
        return
    now = time.time() if now is None else now
    cap = max(floor, chapter_check.CHECK_CAP_SECONDS)
    for row in store.list_tracked_series():
        if row["next_check_at"] is not None:
            continue
        last = row["last_checked"]
        when = now if last is None else chapter_check.next_check_at(
            last, store.chapter_arrivals(row["source"], row["series_id"]), row["check_failures"], floor, cap)
        store.set_next_check(row["source"], row["series_id"], when, last)
    # The interval changed while this ran, so what was just written may be from the old one.
    if _interval_seconds() != floor:
        store.clear_check_schedule()


def _put_off(rows) -> None:
    """A cancelled cycle's unchecked series wait an interval, or the next poll would start them again."""
    floor = _interval_seconds()
    if floor <= 0:
        return
    for row in rows:
        store.set_next_check(row["source"], row["series_id"], time.time() + floor, row["last_checked"])


def due_series(now: float | None = None) -> list:
    """The tracked series a scheduled cycle should check now."""
    if _interval_seconds() <= 0:
        return []
    now = time.time() if now is None else now
    schedule_unscheduled(now)
    extension_only = extension_marker.marked_sources()
    # A removed source stays in: the cycle is what records that it is gone.
    return [r for r in store.list_tracked_series()
            if r["next_check_at"] is not None and r["next_check_at"] <= now
            and (r["source"] in registry.REMOVED_SOURCES
                 or (registry.is_enabled(r["source"]) and r["source"] not in extension_only))]


def check_due(now: float | None = None) -> bool:
    return bool(due_series(now))


def start_check_now(scheduled: bool = False, allow_browser: bool = True) -> bool:
    return job_launch.start_job(CHECK_JOB_ID, run_check_cycle, CHECK_JOB_ID,
                                     scheduled=scheduled, allow_browser=allow_browser,
                                     description="Checking tracked series for new chapters",
                                     line_fields=())


def ensure_scheduler_started(poll_seconds: float = 300.0):
    """Starts (once per process) a daemon thread that kicks off a check
    cycle whenever a tracked series is due. Interval 0 = off."""
    global _scheduler_started
    with _scheduler_lock:
        if _scheduler_started:
            return
        _scheduler_started = True

    def loop():
        while not _scheduler_stop.is_set():
            try:
                if store.list_tracked_series() and check_due():
                    start_check_now(scheduled=True)
            except Exception:
                pass    # a transient DB/lock hiccup shouldn't kill the scheduler
            _scheduler_stop.wait(poll_seconds)

    threading.Thread(target=loop, daemon=True, name="sources-chapter-scheduler").start()


def stop_scheduler() -> None:
    """Stops the scheduler for good in this process (the app's clean
    shutdown, services/shutdown_service.py): it starts no more checks."""
    _scheduler_stop.set()
