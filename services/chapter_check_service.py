"""The chapter check's cycle and scheduler: runs sources.chapter_check over every tracked series as a background job, then auto-imports or saves what it found."""

import threading
import time

import background_jobs
from jobs import job_launch
import db
from lib.errors import ConflictError
from engine_backends.shared import redact_for_storage

from sources import chapter_check, chapter_order, extension_marker, registry, store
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


def _run_claimed_cycle(rows, job_id, adapter_factory, allow_browser: bool = True) -> dict:
    factory = adapter_factory or (lambda name: registry.get_adapter(name))
    extension_only = extension_marker.marked_sources()
    # by_series: [source, series_id, new] per checked series, so each viewer's view of the
    # result can be cut down to the series they track (it never leaves the server).
    summary = {"checked": 0, "new": 0, "errors": {}, "queued": [], "saved": [], "by_series": []}
    cancelled = False
    auto_queue = bool(store.get_setting("auto_queue_new_chapters"))
    for i, row in enumerate(rows, start=1):
        if job_id:
            if background_jobs.is_cancel_requested(job_id):
                _put_off(rows[i - 1:])
                cancelled = True
                break
            background_jobs.update_progress(job_id, (i - 1) / max(len(rows), 1),
                                            "Checking tracked series")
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
        try:
            adapter = factory(row["source"])
            adapter.allow_browser = allow_browser
            # The title gets the chapters in this order, and a site may list the newest first.
            new = chapter_order.reading_order(adapter, chapter_check.check_series(adapter, row))
        except SourceError as e:
            _note_error(summary, row, f"{e.reason.value}: {e}")
            # A check asked for from away never reached a site that needs the browser: no failed read.
            store.mark_checked(row["source"], row["series_id"], error=redact_for_storage(str(e))[:300],
                               failed=allow_browser or e.reason != FailureReason.JAVASCRIPT_REQUIRED)
            continue
        except Exception as e:
            _note_error(summary, row, f"{type(e).__name__}: {e}")
            store.mark_checked(row["source"], row["series_id"], error=redact_for_storage(str(e))[:300],
                               failed=True)
            continue
        summary["checked"] += 1
        summary["new"] += len(new)
        summary["by_series"].append([row["source"], row["series_id"], len(new)])
        # The browser's signed-in profile is the PC owner's. Pages and audio
        # fetched for a series a member tracked, linked or saves are read as
        # an anonymous visitor, so the owner's sign-in never reaches them.
        owner_browser = (allow_browser and row.get("linked_by_user_id") is None
                         and row.get("save_cbz_by_user_id") is None)
        adapter.allow_browser = owner_browser
        # A source that reads nothing without the browser would fail each
        # chapter with its own text, which blames a request not from this PC.
        withheld = (MEMBER_NO_BROWSER.format(source=adapter.display_name or row["source"])
                    if allow_browser and not owner_browser and adapter.needs_browser else None)
        if row.get("save_cbz"):
            _save_new(adapter, row, new, summary, withheld)
        # A series' own choice wins over the global switch, so a series added from Browse downloads
        # even while the global switch is off; None means it never made one.
        series_auto = row.get("auto_import")
        if new and (auto_queue if series_auto is None else bool(series_auto)) and row.get("drama_id"):
            from sources.pipeline import start_import
            if db.get_drama(row["drama_id"]) is None or not _link_owner_can_edit(row):
                _note_error(summary, row, LINK_UNAVAILABLE)
                store.mark_checked(row["source"], row["series_id"], error=LINK_UNAVAILABLE)
                continue
            if withheld:
                _note_error(summary, row, f"Auto-import skipped: {withheld}")
                store.record_import_retry(
                    row["source"], row["series_id"], row["drama_id"],
                    [(c.chapter_id, redact_for_storage(c.title or ""), "not_attempted", withheld)
                     for c in new])
                store.mark_checked(row["source"], row["series_id"],
                                   error=f"Auto-import skipped: {withheld}"[:300])
                continue
            try:
                queued = start_import(row["source"], row["series_id"], new, row["drama_id"],
                                      series_url=row.get("url") or "", allow_browser=owner_browser)
                error = "" if queued else BUSY_IMPORT
            except ConflictError as e:
                # The drama is being deleted or cleaned up right now.
                error = redact_for_storage(str(e))[:300]
            if error:
                # The new chapters are already known, so a later check won't offer
                # them again: they wait in the retry list instead.
                _note_error(summary, row, error)
                store.record_import_retry(
                    row["source"], row["series_id"], row["drama_id"],
                    [(c.chapter_id, redact_for_storage(c.title or ""), "not_attempted", error)
                     for c in new])
                store.mark_checked(row["source"], row["series_id"], error=error)
                continue
            summary["queued"].append(row["title"])
    schedule_unscheduled()
    if job_id:
        background_jobs.set_result(job_id, summary)
        if cancelled:
            raise background_jobs.JobCancelled(job_id)
    return summary


def _save_new(adapter, row, new, summary, withheld=None):
    """Saves a series' new chapters as CBZ files, plus the ones an earlier
    check failed to save: the chapters are marked known before this runs,
    so a failed save is kept in `save_pending` and retried each check until
    it is saved (or the site no longer lists it). One that keeps failing rests
    between tries (chapter_check.resting). A failure is reported in
    the summary like a check error; the chapters stay announced either way.
    `withheld`: why nothing can be saved this check (kept pending)."""
    from services.sources_save_service import save_series_chapters, settle_owed
    source, series_id, saved_for = row["source"], row["series_id"], row.get("save_cbz_by_user_id")
    ids = list(dict.fromkeys(store.save_pending_ids(row) + [str(c.chapter_id) for c in new]))
    if not ids:
        return
    if withheld:
        store.set_save_pending(source, series_id, ids)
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
        store.set_save_pending(source, series_id, ids)
        _note_error(summary, row, f"Saving as CBZ: {redact_for_storage(str(e))[:300]}")
        return
    failed = [r for r in rows if r["outcome"] in ("failed", "not_attempted")]
    still_owed = rests | {r["chapter_id"] for r in failed}
    # In their own order: past its cap the list drops the oldest.
    store.set_save_pending(source, series_id, [c for c in ids if c in still_owed])
    settle_owed(source, series_id, saved_for, rows)
    if any(r["outcome"] == "saved" for r in rows):
        summary["saved"].append(row["title"])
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
