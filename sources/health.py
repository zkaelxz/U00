"""
sources/health.py -- per-source health: 🟢/🟡/🔴, last
success/failure, error type, latency, and the backoff window that keeps a
failing source from being hit again too soon; plus how each stage of a
fetch (search, series page, chapter list, chapter pages) last went.
"""

import math
import time

from . import store
from .models import (ContentHidden, FailureReason, NotSupportedError, SourceError,
                     SourceUnavailable)

GREEN, YELLOW, RED = "🟢", "🟡", "🔴"

# A source goes 🔴 after this many consecutive failed requests (each of
# which already had its own retries), and is then left alone for
# `unavailable_backoff` seconds, doubling on each further failure.
RED_AFTER = 3
# NOT_FOUND (a dead chapter URL) is never recorded here: the site answered, so
# it must not count toward RED_AFTER. LAYOUT_CHANGED is recorded like any
# failure (it means the adapter needs attention).
MAX_BACKOFF = 6 * 3600.0


# Plain-language category for a stored error type (FailureReason value).
# The UI and the App Assistant show this instead of the raw string.
_CATEGORIES = {
    "blocked": ("CLOUDFLARE_CHALLENGE", "BOT_CHALLENGE", "ACCESS_DENIED", "IP_REPUTATION_BLOCK",
                "CDN_RESTRICTION", "GEO_RESTRICTION", "TOS_PROHIBITED"),
    "site_down": ("HTTP_ERROR", "SERVER_ERROR"),
    "page_missing": ("NOT_FOUND",),
    "layout_changed": ("LAYOUT_CHANGED",),
    "slow": ("TIMEOUT", "RATE_LIMIT"),
    "needs_sign_in": ("AUTHENTICATION_REQUIRED", "COOKIE_REQUIRED", "PURCHASE_REQUIRED"),
    "domains_unreachable": ("ALL_DOMAINS_UNREACHABLE",),
}
_CATEGORY_OF = {t: c for c, types in _CATEGORIES.items() for t in types}


def category(error_type) -> str | None:
    """blocked / site_down / page_missing / layout_changed / slow /
    needs_sign_in / domains_unreachable, "other" for any other error type,
    None for no error."""
    if not error_type:
        return None
    return _CATEGORY_OF.get(str(error_type), "other")


def record_success(source: str, latency: float, now: float | None = None):
    now = time.time() if now is None else now
    try:
        with store.connect() as conn:
            conn.execute(
                "INSERT INTO source_health(source, consecutive_failures, last_success, last_latency, "
                "unavailable_until) VALUES(?, 0, ?, ?, NULL) ON CONFLICT(source) DO UPDATE SET "
                "consecutive_failures=0, last_success=excluded.last_success, "
                "last_latency=excluded.last_latency, unavailable_until=NULL",
                (source, now, latency))
    except store.SourcesDatabaseBusy:
        # Health is a record of the fetch, not part of it.
        store.log_dropped("a source health record")


def record_failure(source: str, error_type: str, error: str, now: float | None = None,
                   base_backoff: float | None = None) -> dict:
    now = time.time() if now is None else now
    if base_backoff is None:
        setting = store.get_setting("unavailable_backoff")
        if setting is None:
            raise TypeError("unavailable_backoff has no stored value or default")
        base_backoff = float(setting)
    current = get(source)
    failures = current["consecutive_failures"] + 1
    until = None
    if failures >= RED_AFTER:
        until = now + min(base_backoff * (2 ** (failures - RED_AFTER)), MAX_BACKOFF)
    try:
        with store.connect() as conn:
            conn.execute(
                "INSERT INTO source_health(source, consecutive_failures, last_failure, last_error_type, "
                "last_error, unavailable_until) VALUES(?, ?, ?, ?, ?, ?) ON CONFLICT(source) DO UPDATE "
                "SET consecutive_failures=excluded.consecutive_failures, "
                "last_failure=excluded.last_failure, last_error_type=excluded.last_error_type, "
                "last_error=excluded.last_error, unavailable_until=excluded.unavailable_until",
                (source, failures, now, error_type, store.stored_text(error)[:500], until))
    except store.SourcesDatabaseBusy:
        store.log_dropped("a source health record")
        current["consecutive_failures"] = failures
        return current
    return get(source)


def get(source: str) -> dict:
    with store.connect() as conn:
        row = conn.execute("SELECT * FROM source_health WHERE source=?", (source,)).fetchone()
    if row is None:
        return {"source": source, "consecutive_failures": 0, "last_success": None,
                "last_failure": None, "last_error_type": None, "last_error": None,
                "last_latency": None, "unavailable_until": None}
    return dict(row)


def _light_for(failures: int) -> str:
    if failures >= RED_AFTER:
        return RED
    return YELLOW if failures else GREEN


def light(source: str, now: float | None = None) -> str:
    h = get(source)
    now = time.time() if now is None else now
    if h["unavailable_until"] and h["unavailable_until"] > now:
        return RED
    return _light_for(h["consecutive_failures"])


def retry_after(source: str, now: float | None = None):
    """Seconds until this source may be tried again, or None if it may be
    tried now."""
    now = time.time() if now is None else now
    until = get(source)["unavailable_until"]
    if until and until > now:
        return until - now
    return None


def reset(source: str):
    """A manual "try again now" -- the person's explicit override of the
    backoff window, never something the app does on its own."""
    with store.connect() as conn:
        conn.execute("UPDATE source_health SET consecutive_failures=0, unavailable_until=NULL "
                     "WHERE source=?", (source,))


# ---------------------------------------------------------------------------
# The stages of a fetch
# ---------------------------------------------------------------------------

# Only a record: the source's own light and backoff above are what hold requests back.
SEARCH, SERIES, CHAPTERS, PAGES = STAGES = ("search", "series", "chapters", "pages")
# Kept apart from PAGES because a chapter page that opens says nothing about the picture server behind
# it; stages() folds the two into one.
IMAGES = "images"

# The site answered as it should: this work is paid for or off limits.
_WITHHELD = (FailureReason.PURCHASE_REQUIRED.value, FailureReason.TOS_PROHIBITED.value)


def error_kind(exc, allow_browser: bool = True) -> str | None:
    """The FailureReason value a failed fetch is remembered by, or None when it says nothing about the
    site: a fault in the app, the backoff above refusing to ask, or a browser this request may not open."""
    if not isinstance(exc, SourceError) or isinstance(exc, NotSupportedError):
        return None
    if isinstance(exc, SourceUnavailable) and exc.retry_after is not None:
        return None
    if not allow_browser and exc.reason in (FailureReason.JAVASCRIPT_REQUIRED, FailureReason.NOT_INSTALLED):
        return None
    return exc.reason.value


def record_stage(source: str, stage: str, error_type: str | None = None, now: float | None = None) -> None:
    """How one stage of a fetch went; `error_type` (a FailureReason value) when it failed. NOT_FOUND counts
    here, unlike for the source: a site that moved its chapter addresses answers every one with a 404."""
    now = time.time() if now is None else now
    if error_type is None:
        sql = ("INSERT INTO source_stage_health(source, stage, last_success) VALUES(?, ?, ?) "
               "ON CONFLICT(source, stage) DO UPDATE SET consecutive_failures=0, "
               "last_success=excluded.last_success")
        values: tuple = (source, stage, now)
    else:
        sql = ("INSERT INTO source_stage_health(source, stage, consecutive_failures, last_failure, "
               "last_error_type) VALUES(?, ?, 1, ?, ?) ON CONFLICT(source, stage) DO UPDATE SET "
               "consecutive_failures=consecutive_failures+1, last_failure=excluded.last_failure, "
               "last_error_type=excluded.last_error_type")
        values = (source, stage, now, error_type)
    try:
        with store.connect() as conn:
            conn.execute(sql, values)
    except store.SourcesDatabaseBusy:
        store.log_dropped("a source health record")


def stage_error(exc, allow_browser: bool = True) -> str | None:
    """error_kind for a stage: None too for a work the site keeps back, as it says nothing of the next one."""
    kind = error_kind(exc, allow_browser)
    return None if kind in _WITHHELD or isinstance(exc, ContentHidden) else kind


def record_stage_error(source: str, stage: str, exc, allow_browser: bool = True) -> None:
    """record_stage for a fetch that raised, unless the error says nothing about the stage."""
    kind = stage_error(exc, allow_browser)
    if kind is not None:
        record_stage(source, stage, kind)


def stages(source: str) -> dict:
    """{stage: {light, consecutive_failures, last_success, last_failure, last_error_type}} for the STAGES
    used so far."""
    with store.connect() as conn:
        rows = {r["stage"]: _stage_view(r) for r in conn.execute(
            "SELECT * FROM source_stage_health WHERE source=?", (source,))}
    images = rows.pop(IMAGES, None)
    if images is not None:
        # The half that keeps failing speaks for both, or opening a page list would hide that no
        # picture has loaded for a week.
        rows[PAGES] = max(images, rows.get(PAGES, images), key=lambda v: (
            v["consecutive_failures"], v["last_success"] or 0, v["last_failure"] or 0))
    return {stage: rows[stage] for stage in STAGES if stage in rows}


def _stage_view(row) -> dict:
    def number(value):
        # A restored backup file can hold anything in these columns.
        return value if isinstance(value, (int, float)) and math.isfinite(value) else None
    failures = int(number(row["consecutive_failures"]) or 0)
    return {"light": _light_for(failures), "consecutive_failures": failures,
            "last_success": number(row["last_success"]), "last_failure": number(row["last_failure"]),
            "last_error_type": row["last_error_type"]}
