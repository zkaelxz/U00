"""
services/sources_tracking_service.py -- tracked-series upkeep for the API
(Discover/Sources/Live spec S-7): "Check now" and which drama a tracked
series auto-imports into. Moving a series to another source is
services/sources_move_service.py.

`start_check_now` runs `chapter_check_service.run_check_cycle` as the same
background job the scheduler uses (`sources_chapter_check`), so a manual
check and a scheduled one can never run side by side in this process, and
the cycle's own claim (`store.claim_check_cycle`) keeps a second process
from checking at the same time: that
cycle ends with `skipped: true` and checks nothing. The scheduler itself is
started by the API process (`api/background.py`), not here.

A check re-fetches each tracked series' chapter list through the adapter's
paced client and records new chapters as notifications. It downloads
nothing unless the `auto_queue_new_chapters` setting is on and the series
has a drama; then it starts that drama's per-drama import job
(`sourceimport_<id>`). A comic series
with "Save new chapters as CBZ" on (`set_tracked_save`) also has its new
chapters saved as CBZ files into the save folder, during the check.

The result (`GET /api/sources/jobs/sources_chapter_check/result`) is
{checked, new, errors {title: text}, queued [titles], saved [titles],
skipped?}, scrubbed
by `sources_search_service.get_job_result`.
"""

import threading

import background_jobs
import db
from services import ownership_service
from engine_backends.shared import safe_url
from lib.errors import (ConflictError, InvalidInputError, NotFoundError,
                                     UnsupportedOperationError)
from services.sources_registry_service import (follower_id, require_link_editable,
                                               require_member_tracking_room, require_source,
                                               may_change_any_tracked, list_tracked, tracked_row)
from services import sources_search_service as search
from services.sources_search_service import clean_series_id
from services.sources_extension_service import require_not_extension_only
from services import chapter_check_service
from sources import chapter_order, registry, store

CHECK_JOB_ID = chapter_check_service.CHECK_JOB_ID
COMIC_MEDIA_TYPES = ("manhua", "manga", "manhwa")
NOVEL_MEDIA_TYPES = ("novel",)


def start_check_now(local: bool = True, principal=None) -> dict:
    """{job_id}. `local` False: no adapter opens a browser. 422 when the caller tracks nothing;
    409 while a check runs."""
    if not list_tracked(principal):
        raise InvalidInputError("No series is tracked yet. Open a series and track it first.")
    status = background_jobs.get_status(CHECK_JOB_ID)
    if status and status.get("status") in ("running", "queued"):
        raise ConflictError("A check is already running.", details={"job_id": CHECK_JOB_ID})
    if not chapter_check_service.start_check_now(allow_browser=local):
        raise ConflictError("A check is already running.", details={"job_id": CHECK_JOB_ID})
    return {"job_id": CHECK_JOB_ID}


def check_media(source: str, drama: dict):
    """The same media rule as a chapter import: comic sources feed a
    manhua/manga/manhwa drama, text sources a novel drama."""
    cls = registry.adapter_classes().get(source)
    adapter = cls() if cls else None
    media = (drama.get("media_type") or "").lower()
    if adapter is not None and adapter.supports("get_pages"):
        if media not in COMIC_MEDIA_TYPES:
            raise InvalidInputError("Comic chapters import into a manhua, manga or manhwa title.")
    elif media not in NOVEL_MEDIA_TYPES:
        raise InvalidInputError("Novel chapters import into a novel title.")


def set_tracked_drama(source: str, series_id: str, drama_id, principal=None) -> list:
    """Points a tracked series' auto-import at `drama_id` (None clears it).
    Fetches nothing. 404 unknown source, untracked series, a missing drama
    or one the principal can't edit (the auto-import writes chapters into
    it), or a series currently linked to such a drama; 422 a drama of the
    wrong media type. `principal` None is auth off / the PC owner."""
    require_source(source)
    series_id = clean_series_id(series_id)
    tracked_row(source, series_id, principal)
    require_link_editable(source, series_id, principal)
    if drama_id is not None:
        drama = db.get_drama(drama_id)
        if drama is None or not ownership_service.can_edit_drama(principal, drama_id):
            raise NotFoundError(f"No title with id {drama_id}.")
        check_media(source, drama)
    if not store.set_tracked_drama(source, series_id, drama_id,
                                   linked_by_user_id=(principal or {}).get("user_id")):
        raise NotFoundError("That series isn't tracked.")
    return list_tracked(principal)


def set_tracked_save(source: str, series_id: str, save_cbz: bool, principal=None) -> list:
    """Turns saving a tracked comic series' new chapters as CBZ files on or
    off (the check saves them into the save folder; no drama is involved).
    404 unknown source, untracked series, or one linked to a drama the
    principal can't edit (as relinking it); 400 a source without pages."""
    cls = require_source(source)
    series_id = clean_series_id(series_id)
    row = tracked_row(source, series_id, principal)
    require_link_editable(source, series_id, principal)
    if (row.get("save_cbz") and not may_change_any_tracked(principal)
            and row.get("save_cbz_by_user_id") != (principal or {}).get("user_id")):
        raise ConflictError("Someone else saves this series as CBZ files, so only they or an "
                            "admin can change it.")
    if not cls().supports("get_pages"):
        raise UnsupportedOperationError("Only comic sources can save chapters as CBZ files.",
                                        details={"reason": "NOT_SUPPORTED"})
    if not store.set_tracked_save(source, series_id, bool(save_cbz),
                                  by_user_id=(principal or {}).get("user_id")):
        raise NotFoundError("That series isn't tracked.")
    return list_tracked(principal)


def set_tracked_auto_import(source: str, series_id: str, auto_import, principal=None) -> list:
    """Turns one tracked series' automatic import of new chapters on or off
    (None follows the global switch). Fetches nothing. Allowed for whoever
    may relink it: 404 unknown source, untracked series, or a series linked
    to a title the principal can't edit. 409 turning it on for a series that
    imports with the PC owner's browser login, unless the owner or an admin asks."""
    require_source(source)
    series_id = clean_series_id(series_id)
    row = tracked_row(source, series_id, principal)
    require_link_editable(source, series_id, principal)
    # chapter_check_service imports a series no account linked or saves with the PC's browser
    # sign-in; the toggle records no account, so a member must not switch that on.
    if (auto_import is not False and row.get("linked_by_user_id") is None
            and row.get("save_cbz_by_user_id") is None and not may_change_any_tracked(principal)):
        raise ConflictError("This series was linked at the PC and imports with the PC's browser sign-in, "
                            "so only the PC owner or an admin can turn its automatic import on.")
    if not store.set_tracked_auto_import(source, series_id, auto_import):
        raise NotFoundError("That series isn't tracked.")
    return list_tracked(principal)


# One follow at a time: each runs paced site fetches on a shared worker thread, and a
# phone that loops would otherwise starve every other request of the household.
_follow_lock = threading.Lock()
MAX_FOLLOW_URL = 2000


def follow_from_page(url: str, principal=None) -> dict:
    """Tracks the series a Quick read/Grab page belongs to, so its new chapters raise the
    existing "chapters" alert. {title, already}. The series' current chapters are recorded as
    known, as Open-the-series-then-Track does, so the first check announces nothing old.
    422 for a site no source matches or a page that is neither a series nor a chapter;
    409 while another follow is running."""
    url = (url or "").strip()
    if len(url) > MAX_FOLLOW_URL or any(ord(c) < 32 for c in url):
        raise InvalidInputError("That page address isn't one Baihe can follow.")
    cls = registry.adapter_class_for_url(url) if url else None
    if cls is None:
        raise InvalidInputError("Baihe has no source for this site, so it can't watch it for new chapters.")
    if not _follow_lock.acquire(blocking=False):
        raise ConflictError("Another series is being followed. Try again in a moment.")
    try:
        return _follow_locked(cls, url, principal)
    finally:
        _follow_lock.release()


def _follow_locked(cls, url: str, principal) -> dict:
    name = cls.name
    search.enabled_source(name)
    adapter = registry.get_adapter(name)
    # A phone asked, not this PC: no adapter opens a browser for it.
    adapter.allow_browser = False
    parsed = adapter.parse_url(url)
    if parsed is None:
        raise InvalidInputError("Open a series or chapter page of this site first.")
    kind, ref = parsed
    series_id = clean_series_id(ref if kind == "series" else ref.series_id)

    fid = follower_id(principal)
    if fid is None:
        raise InvalidInputError("This view can't track series.")

    def tracked_title():
        """The title of the series when someone tracks it already; the caller then follows it too."""
        row = next((r for r in store.list_tracked_series()
                    if (r["source"], r["series_id"]) == (name, series_id)), None)
        if row is None:
            return None
        if fid not in store.followers().get((name, series_id), set()):
            require_member_tracking_room(principal)
        store.follow_series(name, series_id, fid)
        return search.scrub(row["title"])

    if (found := tracked_title()) is not None:
        return {"title": found, "already": True}
    require_member_tracking_room(principal)
    try:
        search.ladder.check_terms(name, adapter.capabilities())
        info = adapter.get_series(series_id) if adapter.supports("get_series") else None
        chapters = chapter_order.reading_order(adapter, adapter.get_chapters(series_id))
    except Exception as e:
        raise InvalidInputError(search.error_view(e, name)["message"]) from None
    # The fetch is slow; someone may have tracked (and linked to a title) meanwhile, and the
    # write below is an upsert that would drop that link.
    if (found := tracked_title()) is not None:
        return {"title": found, "already": True}
    title = search.scrub((getattr(info, "title", "") or "").strip()[:200]) or series_id
    store.track_series(name, series_id, title, safe_url(getattr(info, "url", "")), None,
                       known_chapters=chapters,
                       linked_by_user_id=(principal or {}).get("user_id"), follower_id=fid)
    return {"title": title, "already": False}
