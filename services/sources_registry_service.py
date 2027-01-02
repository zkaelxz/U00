"""
services/sources_registry_service.py -- the Sources catalog and status for
the API (read-only part; a later part adds the config writes
below). This is NOT the Workspace Source stage (services/source_service.py).

Everything returned is plain dicts. Nothing here returns a proxy URL, a
filesystem path, a signed-in profile's contents, a rule body of a saved
site profile or a query string: URLs are reduced to scheme+host+path and
free text goes through `_scrub` (secrets via engine_backends.shared.redact_secrets,
then paths and URL queries).

ToS/robots enforcement is OFF by user decision (user decision 2026-09-29), so
the recorded `terms` block is information only: nothing here ever says a
source is "permitted".

First-use write: `sources.store.connect()` creates `<library>/sources.db`
and its schema on first use, so even these GETs may create that file (tests
use an isolated library dir via `isolated_db`).
"""

import re
from typing import Any, overload
from urllib.parse import urlsplit

import db
import env_reader
from lib import url_guard
from services import ownership_service, settings_service
from lib.errors import (ConflictError, InvalidInputError, NotFoundError,
                                     UnsupportedOperationError)
from services import private_sites_service
from services.sources_extension_service import (
    _ROTATING_EXTENSION_ONLY_HOST, EXTENSION_ONLY_SITES, FOLLOW_RECORD_KEY, MAX_REJECTED, follow_rotating_host, ROTATING_SITE_NAME, require_not_extension_only)
from sources import domains
from sources import auth_browser, cache as src_cache, extension_marker, health, ladder, pacing, registry, store
from sources import http as src_http
from sources import http_transport
from sources import profiles as src_profiles
from engine_backends.shared import redact_secrets, RELATIVE_QUERY, safe_url, strip_url_queries

_LIGHTS = {health.GREEN: "green", health.YELLOW: "yellow", health.RED: "red"}
# A site that refuses, asks for a sign-in or changed its pages did answer.
_NO_ANSWER = ("HTTP_ERROR", "SERVER_ERROR", "TIMEOUT", "ALL_DOMAINS_UNREACHABLE")

# Settings the API exposes (numbers/enums/bools only). http_proxy_url and
# page_server_enabled are deliberately absent: a proxy URL is a secret-ish
# value and an SSRF/exfiltration pivot if a remote client could set it.
SETTING_KEYS = (
    "pace_min_delay", "pace_max_delay", "max_concurrent", "max_retries",
    "session_break_min_requests", "session_break_max_requests",
    "session_break_min_delay", "session_break_max_delay",
    "cache_mode", "cache_max_mb", "check_interval_hours", "auto_queue_new_chapters",
    "demo_source_enabled", "extraction_diagnostics", "import_allowed_hosts",
    "blacktoon_host",
)
MAX_IMPORT_HOSTS = 100
_HOST_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")

# ---------------------------------------------------------------------------
# Scrubbing
# ---------------------------------------------------------------------------

_WIN_PATH = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s\"'<>]*")
_UNC_PATH = re.compile(r"\\\\[^\s\"'<>]+")
_POSIX_PATH = re.compile(r"(?<![\w:/.\-])(?:~|\.{1,2})?/(?:[\w.\-~@+ ]+/)+[\w.\-~@+]*|"
                         r"(?<![\w:/.\-])~/[\w.\-~@+]+")


@overload
def scrub(text: None) -> None: ...
@overload
def scrub(text: object) -> str: ...
def scrub(text):
    """Free text safe to show: secrets redacted, URL queries and filesystem
    paths (including the library folder) removed."""
    if text is None:
        return None
    text = str(text)
    lib = str(getattr(db, "LIBRARY_DIR", "") or "")
    if lib:
        text = text.replace(lib, "[path]")
    text = redact_secrets(text)
    text = strip_url_queries(text)
    text = _UNC_PATH.sub("[path]", text)
    text = _WIN_PATH.sub("[path]", text)
    text = _POSIX_PATH.sub("[path]", text)
    text = RELATIVE_QUERY.sub("", text)
    return text


@overload
def scrub_any(value: dict) -> dict: ...
@overload
def scrub_any(value: Any) -> Any: ...
def scrub_any(value):
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict):
        return {str(k): scrub_any(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [scrub_any(v) for v in value]
    return value


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _visible_classes() -> dict:
    """Adapter classes the API lists. The offline demo source is hidden
    unless switched on."""
    out = {}
    for name, cls in registry.adapter_classes().items():
        if getattr(cls, "is_demo", False) and not store.get_setting("demo_source_enabled"):
            continue
        out[name] = cls
    return out


def require_source(name: str):
    cls = _visible_classes().get(name)
    if cls is None:
        raise NotFoundError(registry.SOURCE_REMOVED if name in registry.REMOVED_SOURCES
                            else "No such source.")
    return cls


def import_supported(adapter) -> bool:
    return bool(adapter.supports("get_pages") or adapter.supports("get_chapter_text"))


def health_view(name: str) -> dict:
    h = health.get(name)
    used = health.stages(name)
    return {
        "light": _LIGHTS.get(health.light(name), "green"),
        "consecutive_failures": h["consecutive_failures"],
        "last_success": h["last_success"],
        "last_failure": h["last_failure"],
        "last_error_type": scrub(h["last_error_type"]),
        "last_error_category": health.category(h["last_error_type"]),
        "last_latency": h["last_latency"],
        "unavailable_until": h["unavailable_until"],
        "retry_after": health.retry_after(name),
        "stages": [_stage_view(stage, used.get(stage, {})) for stage in require_source(name)().stages()],
    }


def failing_stages(name: str, adapter) -> list:
    """The stages health_view shows as red, so a site's one-line status and its part-by-part details agree."""
    used = health.stages(name)
    return [stage for stage in adapter.stages() if _LIGHTS.get(used.get(stage, {}).get("light", "")) == "red"]


def _stage_view(stage: str, went: dict) -> dict:
    """`went` is empty for a stage nobody has used yet."""
    return {"stage": stage, "light": _LIGHTS.get(went.get("light", "")), "last_success": went.get("last_success"),
            "last_failure": went.get("last_failure"),
            "last_error_category": health.category(went.get("last_error_type"))}


def _summary(name: str, cls) -> dict:
    adapter = cls()
    return {
        "name": name,
        "display_name": cls.display_name or name,
        "homepage": domains.current_homepage(cls),
        "content_types": list(cls.content_types),
        "languages": list(cls.languages),
        "supports": {m: bool(adapter.supports(m)) for m in
                     ("search", "popular", "latest", "get_series", "get_chapters", "get_pages", "download_page",
                      "get_chapter_text", "get_audio_url", "login")},
        "import_supported": import_supported(adapter),
        "auth_supported": bool(cls.auth_supported),
        "supports_adult_toggle": bool(cls.supports_adult_toggle),
        "needs_browser": bool(cls.needs_browser),
        "enabled": registry.is_enabled(name),
        "adult_enabled": bool(cls.supports_adult_toggle and store.adult_enabled(name)),
        "health": _LIGHTS.get(health.light(name), "green"),
        "has_saved_signin": bool(auth_browser.has_profile("", name)),
        "watermark_auto": store.watermark_auto(name),
        "pace": pacing.effective_level(cls.pacing_profile, store.source_pace(name)),
        "fast_allowed": bool(cls.pacing_profile.fast_allowed),
        "slowed_down": pacing.is_slowed(name),
        "extension_only": extension_marker.is_marked(name),
        "failing_stages": failing_stages(name, adapter),
        "filter_schema": adapter.filter_schema(),
    }


# ---------------------------------------------------------------------------
# Reads (S-1)
# ---------------------------------------------------------------------------

def list_sources() -> list:
    with store.settings_read_memo():
        return [_summary(name, cls) for name, cls in _visible_classes().items()
                if not registry.is_unlisted(cls)]


def get_source(name: str) -> dict:
    cls = require_source(name)
    adapter = cls()
    caps = ladder.apply_terms(ladder.load_capabilities(name, adapter.capabilities()))
    d = caps.to_dict()
    tiers = {t: {"tested": bool(r.get("tested")), "ok": bool(r.get("ok")),
                 "reason": r.get("reason"), "detail": scrub(r.get("detail")), "at": r.get("at")}
             for t, r in d.get("tiers", {}).items()}
    out = _summary(name, cls)
    out.update({
        "status": d["status"],
        "technical_status": d["technical_status"],
        "access_method": d["access_method"],
        "content_access_status": d["content_access_status"],
        # The separate access fields, never collapsed into one verdict.
        "authentication_required": d["authentication_required"],
        "purchase_required": d["purchase_required"],
        "technical_protection": d["technical_protection"],
        "automation_permission": d["automation_permission"],
        "ai_ml_use": d["ai_ml_use"],
        "tiers": tiers,
        "technical": scrub_any(d["technical"]),
        # Recorded findings, read-only information. Enforcement is OFF, so
        # this never means "permitted".
        "terms": scrub_any(d["terms"]),
        "terms_enforced": False,
        "health_detail": health_view(name),
        **extension_marker.view(name, tiers),
    })
    return out


def list_attempts(name: str, limit: int = 50) -> list:
    require_source(name)
    out = []
    for a in store.recent_attempts(name, limit=limit):
        handoff = a.get("handoff") or {}
        out.append({
            "url": safe_url(a.get("url")),
            "created_at": a.get("created_at"),
            "tier": a.get("tier"),
            "test_now": bool(a.get("test_now")),
            "ok": a.get("ok"),
            "technical_status": a.get("technical_status"),
            "capability_status": a.get("capability_status"),
            "reasons": [scrub(r) for r in (a.get("reasons") or [])],
            "lines": [scrub(x) for x in (a.get("lines") or [])],
            "handoff": ({"tier": handoff.get("tier"), "reason": scrub(handoff.get("reason")),
                         "url": safe_url(handoff.get("url"))} if handoff else None),
        })
    return out


def get_settings() -> dict:
    s = store.all_settings()
    out = {k: s[k] for k in SETTING_KEYS}
    out["proxy_configured"] = bool(str(s.get("http_proxy_url") or "").strip())
    out["cache_modes"] = list(src_cache.MODES)
    stats = src_cache.RawCache().stats()
    out["cache"] = {"entries": stats["entries"], "bytes": stats["bytes"]}
    rec = s.get(FOLLOW_RECORD_KEY)
    out["blacktoon_followed"] = ({"host": rec["host"], "previous": rec["previous"]}
                                 if isinstance(rec, dict) and rec.get("host") == s.get("blacktoon_host") else None)
    # The owner's private list first (it carries the labels); the built-in names fill in for any host it lacks.
    private = private_sites_service.entries()
    listed = {private_sites_service.host_of(e["url"]) for e in private}
    out["extension_sites"] = (
        [{"name": e["name"], "host": private_sites_service.host_of(e["url"]), "lang": e["lang"],
          "content_type": e["content_type"], "screenshot_only": e["screenshot_only"],
          "extension_only": e["extension_only"]} for e in private]
        + [{"name": n, "host": (s.get("blacktoon_host") or h) if n == ROTATING_SITE_NAME else h,
            "rotating": n == ROTATING_SITE_NAME}
           for n, h in EXTENSION_ONLY_SITES if (s.get("blacktoon_host") or h) not in listed])
    return out


def list_profiles() -> list:
    """Saved per-domain extraction profiles: version summaries only, never
    the rules themselves."""
    out = []
    for domain in src_profiles.list_domains():
        vs = []
        for v in src_profiles.versions(domain):
            fail = v.get("last_failure") or {}
            vs.append({
                "version": v.get("version"), "kind": v.get("kind"), "status": v.get("status"),
                "origin": scrub(v.get("origin")), "created_at": v.get("created_at"),
                "approved": bool(v.get("approved")), "failures": v.get("failures") or 0,
                "last_failure_reason": scrub(fail.get("reason")) if fail else None,
                "last_used": v.get("last_used"),
            })
        out.append({"domain": scrub(domain), "versions": vs})
    return out


def follower_id(principal):
    """The id a principal tracks series under (0: the PC owner, auth off), or None for a
    view that tracks nothing (the PC's Guest profile)."""
    if ownership_service.guest_view(principal):
        return None
    uid = ownership_service.user_id(principal)
    if uid is not None:
        return uid
    return 0 if ownership_service.sees_every_job(principal) else None


def sees_all_tracked(principal) -> bool:
    return ownership_service.visible_to_filter(principal) is None


def may_change_any_tracked(principal) -> bool:
    """Changing a series others track is the owner's, or an admin's with the override (an admin
    away from the PC acts as a member)."""
    return ownership_service.may_override(principal) and not ownership_service.guest_view(principal)


def refuse_owner_sign_in(row, principal, what: str) -> None:
    """409 unless the principal may make a tracked series use the PC owner's browser sign-in.
    chapter_check_service downloads with it when no account linked or saves the series. An account
    that only saves it doesn't count here: saving turned off at the PC clears that account, and the
    import would be signed in as the PC owner again."""
    if row.get("linked_by_user_id") is None and not may_change_any_tracked(principal):
        raise ConflictError("This series was set up at the PC and downloads with the PC's browser sign-in, "
                            f"so only the PC owner or an admin can {what}.")


def visible_tracked_keys(principal, writing: bool = False):
    """{(source, series_id)} the principal may see (`writing`: may change), or None for every
    series."""
    if may_change_any_tracked(principal) if writing else sees_all_tracked(principal):
        return None
    fid = follower_id(principal)
    return {k for k, users in store.followers().items() if fid is not None and fid in users}


def tracked_row(source: str, series_id: str, principal, writing: bool = True):
    """The stored row of a tracked series the principal may change (`writing` False: see);
    404 otherwise, so another member's series reads as not tracked."""
    keys = visible_tracked_keys(principal, writing)
    row = next((r for r in store.list_tracked_series()
                if r["source"] == source and r["series_id"] == series_id), None)
    if row is None or (keys is not None and (source, series_id) not in keys):
        raise NotFoundError("That series isn't tracked.")
    return row


def failed_chapter_view(row: dict) -> dict:
    """A chapter in the retry list: what went wrong last, and how often in a row the site failed to give it."""
    return {"chapter_id": row["chapter_id"], "title": scrub(row["title"] or ""), "error": scrub(row["error"] or ""),
            "attempts": row["attempts"], "last_attempt": row["last_attempt"],
            "error_category": health.category(row["error_kind"])}


def _failing_saves(row: dict, failing: list, principal) -> list:
    """The chapters of a tracked series that its CBZ auto-save keeps failing to get, for the account it
    saves for only: anyone else's retry would save the chapter for themselves."""
    from services.sources_url_service import without_urls
    if not failing or not row.get("save_cbz") or row.get("save_cbz_by_user_id") != (principal or {}).get("user_id"):
        return []
    owed = store.save_pending_ids(row)
    # The category says it all where there is one, and a failed connection's own text names the host and the page.
    return [{**view, "error": without_urls({"message": view["error"]})["message"]
             if view["error_category"] in (None, "other") else ""}
            for view in map(failed_chapter_view, failing) if view["chapter_id"] in owed]


def _site_trouble(row, light: str | None) -> dict:
    """Why a tracked series may need another source (`light` None: checks skip it on purpose)."""
    trouble = since = None
    if row["source"] in registry.REMOVED_SOURCES:
        trouble = "removed"
    elif light == health.RED or (light and row["check_failures"]):
        last = health.get(row["source"])
        if last["last_error_type"] in _NO_ANSWER and last["last_failure"] > (last["last_success"] or 0):
            trouble, since = "silent", last["last_success"]
        elif row["check_failures"]:
            trouble = "unreadable"
    return {"site_trouble": trouble, "silent_since": since}


def list_tracked(principal=None) -> list:
    """The tracked series the principal may see: their own for a member, every one for the
    owner and admins. A linked drama the principal can't see is reported as `drama_id: None`,
    so a private drama's id doesn't leak."""
    keys = visible_tracked_keys(principal)

    def linked(drama_id):
        if drama_id is None or ownership_service.can_see_drama(principal, drama_id):
            return drama_id
        return None
    marks = extension_marker.marked_sources()
    checks_on = store.get_setting("check_interval_hours")
    rows = [r for r in store.list_tracked_series() if keys is None or (r["source"], r["series_id"]) in keys]
    lights = {source: health.light(source) for source in {r["source"] for r in rows} - marks.keys()}
    failing = store.failing_saves()

    def next_check(row):
        skipped = row["source"] in marks or not registry.is_enabled(row["source"])
        return row["next_check_at"] if checks_on and not skipped else None
    return [{"source": r["source"], "series_id": r["series_id"], "title": scrub(r["title"]),
             "extension_only": r["source"] in marks,
             "url": safe_url(r.get("url")), "drama_id": linked(r.get("drama_id")),
             "last_checked": r.get("last_checked"),
             "next_check_at": next_check(r),
             "last_check_error": (registry.SOURCE_REMOVED if r["source"] in registry.REMOVED_SOURCES
                                  else scrub(r.get("last_check_error"))),
             "save_cbz": bool(r.get("save_cbz")),
             "failing_saves": _failing_saves(r, failing.get((r["source"], r["series_id"]), []), principal),
             "auto_import": None if r.get("auto_import") is None else bool(r["auto_import"]),
             **_site_trouble(r, lights.get(r["source"]))}
            for r in rows]


def notice_follower_filter(principal):
    """list_notifications' follower_id for this principal: None for every series, -1 for none."""
    if sees_all_tracked(principal):
        return None
    fid = follower_id(principal)
    return -1 if fid is None else fid


def list_notifications(include_dismissed: bool = False, user_id: int = 0, principal=None) -> list:
    return [{"id": r["id"], "source": r["source"], "series_id": r["series_id"],
             "chapter_id": r["chapter_id"], "title": scrub(r.get("title")),
             "created_at": r["created_at"], "dismissed": bool(r["dismissed"])}
            for r in store.list_notifications(include_dismissed=include_dismissed, user_id=user_id,
                                              follower_id=notice_follower_filter(principal))]


# ---------------------------------------------------------------------------
# Writes (S-2). All POST at the router; each verifies the source, domain or id
# exists before it changes anything.
# ---------------------------------------------------------------------------

# http_proxy_url and
# page_server_enabled are NOT settable here (a proxy URL set by a remote
# client is an exfiltration/SSRF pivot; the page server opens a port).
_RANGES = {
    "pace_min_delay": (0.0, 60.0), "pace_max_delay": (0.0, 120.0),
    "max_concurrent": (1, 4), "max_retries": (0, 6),
    "session_break_min_requests": (0, 200), "session_break_max_requests": (0, 200),
    "session_break_min_delay": (0.0, 600.0), "session_break_max_delay": (0.0, 900.0),
    "check_interval_hours": (0, 168),
    "cache_max_mb": (0, 1_000_000),
}
_BOOLS = ("auto_queue_new_chapters", "demo_source_enabled", "extraction_diagnostics")


def _num(key, value):
    lo, hi = _RANGES[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidInputError(f"{key} must be a number.")
    if not lo <= value <= hi:
        raise InvalidInputError(f"{key} must be between {lo} and {hi}.")
    return type(store.DEFAULT_SETTINGS[key])(value)


def set_source_enabled(name: str, enabled: bool) -> dict:
    cls = require_source(name)
    registry.set_enabled(name, bool(enabled))
    return _summary(name, cls)


def set_adult_enabled(name: str, enabled: bool) -> dict:
    cls = require_source(name)
    if not cls.supports_adult_toggle:
        raise UnsupportedOperationError("This source has no adult-content switch.")
    store.set_adult_enabled(name, bool(enabled))
    return _summary(name, cls)


def set_watermark_auto(name: str, enabled: bool) -> dict:
    cls = require_source(name)
    store.set_watermark_auto(name, bool(enabled))
    return _summary(name, cls)


def set_source_pace(name: str, level) -> dict:
    cls = require_source(name)
    if level not in pacing.LEVELS:
        raise InvalidInputError("pace must be one of: " + ", ".join(pacing.LEVELS))
    if level == "fast" and not cls.pacing_profile.fast_allowed:
        raise InvalidInputError("Fast isn't available for this source: its pacing hasn't "
                                "been checked against the site's rules.")
    store.set_source_pace(name, level)
    return _summary(name, cls)


def set_extension_only(name: str, extension_only: bool, note=None, principal=None) -> dict:
    """Marks or clears "works only through the browser extension". Records the person's
    claim; it changes no test result. 404 unknown source; 422 a note that is too long
    as typed (a note that scrubbing lengthens is cut to the limit)."""
    require_source(name)
    if not extension_only:
        extension_marker.clear(name)
        return extension_marker.view(name)
    try:
        # Scrubbing can lengthen the text ("C:/ " becomes "[path] "), so the stored note is cut
        # after it; a 422 would reject a note the person was allowed to type and can't see grow.
        text = scrub(extension_marker.clean_note(note))[:extension_marker.MAX_NOTE_LEN].strip()
    except ValueError as e:
        raise InvalidInputError(str(e)) from None
    uid = None if principal is None else principal.get("user_id")
    extension_marker.mark(name, uid, text)
    return extension_marker.view(name, ladder.load_capabilities(name).to_dict().get("tiers"))


def _rotating_host(value) -> str:
    """The rotating site's address in use now; empty goes back to the built-in one. It must still match
    the pattern the import stop uses, or a pasted link to the new address would no longer be stopped."""
    if value in (None, ""):
        return ""
    if not isinstance(value, str):
        raise InvalidInputError("Give a web address such as example.com.")
    host = _import_hosts([value])[0]
    if not _ROTATING_EXTENSION_ONLY_HOST.search(host):
        raise InvalidInputError("That address does not look like this site's: its name keeps a changing number.")
    return host


def _settle_followed_host(chosen: str) -> None:
    """Any save of the address closes the automatic change for good: keeping it is the default, and
    going back to the previous address (Undo) also stops that address coming back by itself."""
    rec = store.get_setting(FOLLOW_RECORD_KEY)
    if not isinstance(rec, dict):
        return
    if chosen != rec.get("host"):
        rejected = [h for h in (store.get_setting("blacktoon_follow_rejected") or []) if h != rec.get("host")]
        store.set_setting("blacktoon_follow_rejected", ([rec.get("host")] + rejected)[:MAX_REJECTED])
    store.set_setting(FOLLOW_RECORD_KEY, None)


def follow_rotating_site() -> dict:
    """Looks for a moved address (rate-limited inside) and answers with the settings."""
    follow_rotating_host()
    return get_settings()


def _import_hosts(value) -> list:
    """Hosts, lower-cased and de-duplicated; a pasted link is cut to its host."""
    if not isinstance(value, list) or len(value) > MAX_IMPORT_HOSTS:
        raise InvalidInputError(f"Give a list of at most {MAX_IMPORT_HOSTS} sites.")
    out = []
    for item in value:
        text = str(item or "").strip().lower() if isinstance(item, str) else ""
        if "//" in text:
            try:
                text = urlsplit(text).hostname or ""
            except ValueError:
                text = ""
        text = text.split("/", 1)[0].rstrip(".")
        if text.startswith("www."):
            text = text[4:]
        labels = text.split(".")
        if (len(text) > 253 or len(labels) < 2
                or not all(_HOST_LABEL.match(label) for label in labels)):
            raise InvalidInputError("Each allowed site is a web address such as example.com.")
        if text not in out:
            out.append(text)
    return out


def clean_import_hosts(value) -> list:
    """The same cleaning the Sites-allowed-from-away box applies, for the owner's setup file."""
    return _import_hosts(value)


def update_settings(changes: dict) -> dict:
    """Partial update of the whitelisted settings. Unknown keys (including
    http_proxy_url and page_server_enabled) are rejected. The pacing floor:
    pace_min_delay may not go below the built-in default. reset_pacing_state()
    runs after saving."""
    changes = dict(changes or {})
    if not changes:
        raise InvalidInputError("No settings to change.")
    unknown = sorted(set(changes) - set(SETTING_KEYS))
    if unknown:
        raise InvalidInputError("These settings can't be changed through the API: "
                                + ", ".join(unknown))
    clean = {}
    for k, v in changes.items():
        if k in _RANGES:
            clean[k] = _num(k, v)
        elif k in _BOOLS:
            if not isinstance(v, bool):
                raise InvalidInputError(f"{k} must be true or false.")
            clean[k] = v
        elif k == "import_allowed_hosts":
            clean[k] = _import_hosts(v)
        elif k == "blacktoon_host":
            clean[k] = _rotating_host(v)
        elif k == "cache_mode":
            if v not in src_cache.MODES:
                raise InvalidInputError("cache_mode must be one of: " + ", ".join(src_cache.MODES))
            clean[k] = v
    floor = float(store.DEFAULT_SETTINGS["pace_min_delay"])
    if "pace_min_delay" in clean and clean["pace_min_delay"] < floor:
        raise InvalidInputError(f"pace_min_delay can't be below {floor:g} seconds.")
    cur = store.all_settings()
    merged = {**{k: cur[k] for k in SETTING_KEYS}, **clean}
    # A max is never below its min.
    for lo_key, hi_key in (("pace_min_delay", "pace_max_delay"),
                           ("session_break_min_requests", "session_break_max_requests"),
                           ("session_break_min_delay", "session_break_max_delay")):
        if lo_key in clean or hi_key in clean:
            clean[hi_key] = max(merged[lo_key], merged[hi_key])
    if "blacktoon_host" in clean:
        _settle_followed_host(clean["blacktoon_host"])
    for k, v in clean.items():
        store.set_setting(k, v)
    if clean.get("check_interval_hours", cur["check_interval_hours"]) != cur["check_interval_hours"]:
        store.clear_check_schedule()
    src_http.reset_pacing_state(keep_slowdown=True)
    if clean.get("cache_max_mb"):
        # A lowered ceiling applies now, not only after the next import
        # (a raised one finds nothing to remove).
        try:
            src_cache.RawCache().enforce_ceiling()
        except Exception:   # saved either way; the next import trims again
            import applog
            applog.get_logger().warning("Could not trim the source cache", exc_info=True)
    return get_settings()


MAX_PROXY_URL_LEN = 500
MEMBER_TRACKED_LIMIT = 100   # a member's tracked series are all checked hourly on the owner's PC and its internet address


def _proxy_parts(url) -> tuple[str, str | None, str | None]:
    """Validates a proxy URL ("" clears it) and returns (address, user,
    password). The message never names the value."""
    if not isinstance(url, str):
        raise InvalidInputError("The proxy must be text.")
    text = url.strip()
    if not text:
        return "", None, None
    bad = InvalidInputError("Use an http:// or https:// proxy address, e.g. "
                            "http://127.0.0.1:8080.")
    if len(text) > MAX_PROXY_URL_LEN or any(c.isspace() or ord(c) < 32 or ord(c) == 127
                                            for c in text):
        raise bad
    try:
        parts = urlsplit(text)
        host = parts.hostname
        parts.port  # noqa: B018 -- raises ValueError on a bad port
    except ValueError:
        raise bad from None
    if parts.scheme.lower() not in ("http", "https") or not host or parts.query \
            or parts.fragment or parts.path not in ("", "/"):
        raise bad
    return url_guard.split_proxy_signin(text)


def proxy_url_has_signin(url) -> bool:
    """Whether saving `url` writes .env (the route takes the key-write gate
    then). A URL urlsplit refuses has none: _proxy_parts answers it with the
    fixed message, and no traceback carries the text."""
    if not isinstance(url, str):
        return False
    try:
        return "@" in urlsplit(url.strip()).netloc
    except ValueError:
        return False


def _signin_env_lines(user, password) -> dict:
    """The two .env values for a sign-in: escaped so the .env reader (which
    strips quotes) and the URL join (which must not see / ? # @) keep them
    exact; None removes a line."""
    return {http_transport.PROXY_USER_ENV: http_transport.userinfo_form(user or "") or None,
            http_transport.PROXY_PASSWORD_ENV: http_transport.userinfo_form(password or "") or None}


def _saved_signin(env_path) -> dict:
    env = env_reader.read_env_file(env_path)
    return {name: env.get(name) or None
            for name in (http_transport.PROXY_USER_ENV, http_transport.PROXY_PASSWORD_ENV)}


def _store_proxy(address, user, password, env_path, write_env, scrub_old_value=False):
    """.env first, in one rewrite, then the setting; a setting write that
    fails puts the previous .env pair back, so the new sign-in is never sent
    to the old proxy. `scrub_old_value`: the row being replaced holds a
    sign-in, so its bytes must not stay in the file's free pages."""
    env_path = env_path or env_reader.default_env_path()
    before = _saved_signin(env_path) if write_env else None
    if write_env:
        settings_service.set_env_vars(_signin_env_lines(user, password), env_path)
    try:
        # Read per request (sources.http_transport).
        store.set_setting("http_proxy_url", address, scrub_old_value=scrub_old_value)
    except Exception:
        if before is not None:
            settings_service.set_env_vars(before, env_path)
        raise


def set_proxy_url(url, env_path=None, write_env=True) -> dict:
    """PC-only (the route is local_only): sets or clears ("") the HTTP(S)
    proxy every source request goes through. Only the address is kept in
    sources.db; a sign-in in it (user:password@) goes to .env like the
    engine keys, and clearing or replacing the proxy removes it. With
    `write_env` off (the key-write switch is off, so the route refused a
    sign-in already) .env is left exactly as the owner wrote it. Never
    echoed back: settings show `proxy_configured` only, and no error names
    the value. A loopback or private address is allowed here (a local proxy
    is the usual case)."""
    address, user, password = _proxy_parts(url)
    # A row still whole after a failed startup move is being replaced: its bytes must go too.
    _store_proxy(address, user, password, env_path, write_env,
                 scrub_old_value=proxy_url_has_signin(store.get_setting("http_proxy_url")))
    return get_settings()


def move_proxy_signin_to_env(env_path=None) -> bool:
    """Startup, once per stored value: a proxy an older version saved with
    its sign-in in the setting is split, the sign-in written to .env and the
    address alone kept. Returns whether anything moved. When the .env write
    fails the setting stays whole (the transport still uses it as it is) and
    the next start tries again."""
    url = str(store.get_setting("http_proxy_url") or "")
    if not proxy_url_has_signin(url):
        return False
    address, user, password = url_guard.split_proxy_signin(url)
    _store_proxy(address, user, password, env_path, write_env=True, scrub_old_value=True)
    return True


def reset_health(name: str) -> dict:
    require_source(name)
    health.reset(name)
    return health_view(name)


def clear_cache(confirm: bool) -> dict:
    if confirm is not True:
        raise InvalidInputError("Clearing the raw-content cache needs confirm=true.")
    src_cache.RawCache().clear_all()
    stats = src_cache.RawCache().stats()
    return {"entries": stats["entries"], "bytes": stats["bytes"]}


def rollback_profile(domain: str, kind: str, version: int) -> list:
    """Makes an earlier saved profile version active again (nothing is
    deleted). ProfileRejected is not a ServiceError, so it is mapped here."""
    if domain not in src_profiles.list_domains():
        raise NotFoundError("No saved profile for that domain.")
    try:
        src_profiles.rollback(domain, kind, version)
    except src_profiles.ProfileRejected:
        raise NotFoundError("No such profile version.") from None
    return next(d for d in list_profiles() if d["domain"] == scrub(domain))["versions"]


def dismiss_notification(notification_id: int, user_id: int = 0, principal=None) -> dict:
    if notification_id not in {n["id"] for n in list_notifications(True, user_id, principal)}:
        raise NotFoundError("No such notification.")
    store.dismiss_notification(notification_id, user_id)
    return next(n for n in list_notifications(True, user_id, principal)
                if n["id"] == notification_id)


def restore_notification(notification_id: int, user_id: int = 0, principal=None) -> dict:
    if notification_id not in {n["id"] for n in list_notifications(True, user_id, principal)}:
        raise NotFoundError("No such notification.")
    store.restore_notification(notification_id, user_id)
    return next(n for n in list_notifications(True, user_id, principal)
                if n["id"] == notification_id)


def require_link_editable(source: str, series_id: str, principal) -> None:
    """A tracked series auto-imports into its linked drama, so untracking,
    re-tracking or relinking it changes that drama. One linked to a drama
    the principal can't edit is refused like an untracked series (its row
    shows `drama_id: None` to them). A link to a deleted drama doesn't
    block anyone."""
    for r in store.list_tracked_series():
        if r["source"] == source and r["series_id"] == series_id:
            did = r.get("drama_id")
            if did is not None and db.get_drama(did) is not None \
                    and not ownership_service.can_edit_drama(principal, did):
                raise NotFoundError("That series isn't tracked.")
            return


def require_member_tracking_room(principal) -> None:
    """Refuses a member one more tracked series past MEMBER_TRACKED_LIMIT; the
    PC owner (no account) is never counted. Call it only for a new series."""
    uid = (principal or {}).get("user_id")
    if uid is not None and sum(1 for users in store.followers().values() if uid in users
                               ) >= MEMBER_TRACKED_LIMIT:
        raise ConflictError(f"You are already tracking {MEMBER_TRACKED_LIMIT} series, the most a member "
                            "account can. Stop tracking one first.")


def set_tracked(source: str, series_id: str, tracked: bool, title: str = "", url: str = "",
                drama_id: int | None = None, principal=None) -> list:
    """Track or untrack one series. Tracking a new series needs this
    process's finished `sources_series_<source>` result for the same
    series (POST /api/sources/{name}/series): its chapters are recorded as
    known, so the first check announces (and auto-imports) nothing old.
    Without one: 409 "Open the series first". The stored URL is that
    result's scheme+host+path URL; the client's `url` is not used.
    Tracking an already-tracked series only relinks it when `drama_id` is
    given; its known chapters are left alone."""
    from types import SimpleNamespace

    import background_jobs
    from services import sources_search_service as search

    if tracked or source not in registry.REMOVED_SOURCES:
        require_source(source)     # a removed source's series can still be untracked
    if tracked:
        require_not_extension_only(source)
    series_id = (series_id or "").strip()
    if not series_id:
        raise InvalidInputError("series_id is required.")
    fid = follower_id(principal)
    if not tracked:
        tracked_row(source, series_id, principal)
        if fid is not None and fid in store.followers().get((source, series_id), set()):
            store.unfollow_series(source, series_id, fid)
        else:
            # The owner or an admin removing a series only others track.
            require_link_editable(source, series_id, principal)
            store.untrack_series(source, series_id)
        return list_tracked(principal)
    if fid is None:
        raise NotFoundError("That series isn't tracked.")
    if drama_id is not None and (db.get_drama(drama_id) is None or not
                                 ownership_service.can_edit_drama(principal, drama_id)):
        raise NotFoundError(f"No title with id {drama_id}.")
    exists = any(r["source"] == source and r["series_id"] == series_id
                 for r in store.list_tracked_series())
    if fid not in store.followers().get((source, series_id), set()):
        require_member_tracking_room(principal)
    # Asked for an already-tracked series too, so a reply never says whether someone else
    # tracks a series the caller hasn't opened.
    status = background_jobs.get_status(search.SERIES_JOB_PREFIX + source) or {}
    result = status.get("result") if status.get("status") == "done" else None
    if (not isinstance(result, dict) or result.get("series_id") != series_id
            or result.get("error")):
        raise ConflictError("Open the series first, so its current chapters can be "
                            "recorded as already known.", details={"reason": "SERIES_NOT_LOADED"})
    if exists:
        # Someone already tracks it: the caller follows it too. Re-recording the listed
        # chapters as known would hide any released since the last check (never announced
        # or auto-imported), and the upsert would clear the title link when the request
        # names none.
        if drama_id is not None:
            require_link_editable(source, series_id, principal)
            store.set_tracked_drama(source, series_id, drama_id,
                                    linked_by_user_id=(principal or {}).get("user_id"))
        store.follow_series(source, series_id, fid)
        return list_tracked(principal)
    search.refuse_short_list(result, "Not followed yet")
    ids = search.known_chapter_ids(result)
    titles = {str(c.get("chapter_id")): c.get("title") or "" for c in result["chapters"]}
    info = result.get("info") or {}
    store.track_series(source, series_id,
                       (title or "").strip() or info.get("title") or series_id,
                       safe_url(info.get("url")), drama_id,
                       known_chapters=[SimpleNamespace(chapter_id=i, title=titles.get(i, ""))
                                       for i in ids],
                       linked_by_user_id=(principal or {}).get("user_id"), follower_id=fid)
    return list_tracked(principal)
