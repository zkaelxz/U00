"""Owns the private feature-use counter: what is counted, the in-memory buffer, and the aggregate the Feature use pane reads."""

import atexit
import threading
import time

import background_jobs
import db
from services import jobs_service

# Every name in the frontend's Route union (frontend/src/router.ts); tests/test_usage_counts.py fails
# when the router gains one that is missing here, so a new page is never silently uncounted.
PAGE_NAMES = (
    "admin", "benchmark", "comic", "comic-edit", "diagnostics", "discover", "drama", "follow", "following",
    "help", "history", "jobs", "library", "library-tools", "live", "make-subtitles", "manga", "manga-read",
    "manga-series", "move-series", "online-history", "read", "series", "series-list", "settings", "share",
    "source-read", "sources", "sources-manage", "translate", "updates", "watch",
)
STAGE_NAMES = ("source", "translate", "review", "export")
PAGE_ALLOWLIST = frozenset(PAGE_NAMES) | {f"drama:{s}" for s in STAGE_NAMES}

KIND_PAGE, KIND_SETTING = "page", "setting"
WINDOW_DAYS = 30

# Ids with no counter in their name, and prefixes whose tail is a title or model id. Together with
# the job tables' own lists they are everything a job id may be reduced to; the rest is "other".
_EXTRA_IDS = ("nightly_check", "cover_backfill", "benchmark_lab", "real_model_check", "scanlate_typeset_all",
              "asmr_vad_download", "bulk_series_translate", "cover_site_refresh", "duplicate_scan",
              "ffmpeg_install", "library_export_zip", "link_scan", "sources_browse")
_EXTRA_PREFIXES = ("voiceclips_", "voicetest_", "model_download_", "bulkpoll_", "glossary_name_report_")
# Jobs the app starts without being asked. A job id can't say who started it, so only ids that are
# never started by hand are listed.
_AUTOMATIC_IDS = frozenset({"library_auto_backup", "nightly_check", "sources_chapter_check"})
_AUTOMATIC_PREFIXES = ("earmarks_", "voiceclips_")

_lock = threading.Lock()
_pending: dict = {}
_atexit_registered = False


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _bump(kind: str, name: str) -> None:
    key = (_today(), kind, name)
    with _lock:
        _pending[key] = _pending.get(key, 0) + 1


def record_page(page) -> bool:
    """Counts one open of a page the client named; anything off the allowlist is dropped."""
    if not isinstance(page, str) or page not in PAGE_ALLOWLIST:
        return False
    _bump(KIND_PAGE, page)
    return True


def record_setting(key) -> None:
    """Counts a change to a setting by its key, never the value. Callers pass validated keys only."""
    if isinstance(key, str) and key:
        _bump(KIND_SETTING, key)


def flush() -> None:
    """Writes the buffer to the database. Never raises; a failed write keeps its counts for the next try."""
    global _pending
    with _lock:
        taken, _pending = _pending, {}
    if not taken:
        return
    try:
        db.add_usage_counts(taken)
    except Exception:
        with _lock:
            for key, n in taken.items():
                _pending[key] = _pending.get(key, 0) + n


def discard_pending() -> None:
    """For a library reset: counts made before it must not land in the new, empty library."""
    with _lock:
        _pending.clear()


def prune() -> None:
    try:
        db.prune_usage_counts()
    except Exception:
        pass


def register_exit_flush() -> None:
    """Registered from the server's start-up, not at import, so tests never run it."""
    global _atexit_registered
    if not _atexit_registered:
        _atexit_registered = True
        atexit.register(flush)


def job_kind(job_id) -> tuple:
    """(name, automatic) for a finished job's id. The name is an allowlisted id or prefix without its
    tail, so no title id, model id or path survives; anything unmatched is "other"."""
    job_id = str(job_id or "")
    name = "other"
    if job_id in jobs_service.JOB_PAGE_BY_ID or job_id in _EXTRA_IDS:
        name = job_id
    else:
        prefixes = (background_jobs.DRAMA_JOB_PREFIXES + tuple(jobs_service.JOB_PAGE_BY_PREFIX)
                    + _EXTRA_PREFIXES)
        matched = [p for p in prefixes if job_id.startswith(p)]
        if matched:
            name = max(matched, key=len).rstrip("_")
    automatic = job_id in _AUTOMATIC_IDS or job_id.startswith(_AUTOMATIC_PREFIXES)
    return name, automatic


def _ai_name(operation) -> str:
    text = str(operation or "").strip().lower()
    return text if 0 < len(text) <= 40 and all(c.isalnum() or c in "_- " for c in text) else "other"


def _rows(days_by_name: dict, cutoff: str) -> list:
    out = [{"name": name, "last30": sum(n for d, n in days.items() if d >= cutoff),
            "total": sum(days.values())} for name, days in days_by_name.items()]
    return sorted(out, key=lambda r: (-r["last30"], -r["total"], r["name"]))


def _add(target: dict, name: str, day, n: int = 1) -> None:
    if day:
        days = target.setdefault(name, {})
        days[day] = days.get(day, 0) + n


def overview() -> dict:
    """The aggregates the Feature use pane shows: names and counts per day only. Pending counts are
    flushed first so the pane is current."""
    flush()
    cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - WINDOW_DAYS * 86400))
    stored = db.read_usage_counts()
    pages, settings = {}, {}
    for row in stored:
        _add(pages if row["kind"] == KIND_PAGE else settings, row["name"], row["day"], row["n"])
    manual, automatic = {}, {}
    for row in db.job_id_days():
        name, auto = job_kind(row["job_id"])
        _add(automatic if auto else manual, name, row["day"])
    ai = {}
    for row in db.ai_operation_days():
        _add(ai, _ai_name(row["operation"]), row["day"])
    return {
        "since": min((r["day"] for r in stored), default=None),
        "known_pages": sorted(PAGE_ALLOWLIST),
        "pages": _rows(pages, cutoff),
        "jobs_manual": _rows(manual, cutoff),
        "jobs_automatic": _rows(automatic, cutoff),
        "ai": _rows(ai, cutoff),
        "settings": _rows(settings, cutoff),
    }
