"""
services/discover_lookup_service.py -- Discover's network helpers (spec
slice D-2): query translation, baihehub search,
import suggestion from a page, bulk listing extraction, bulk commit and
navigation help.

Rules (spec sections 3 and 5):
  - The engine is chosen by name only, whitelisted on `supports_reference`,
    and its key is resolved server-side. No key is ever accepted from or
    returned to a client.
  - Every user-supplied URL is fetched through `services.safe_fetch`
    (public hosts only, pinned, capped, static). Never `page_fetch`
    or a rendered browser.
  - `ladder.check_terms` is called at the fetch boundary (currently a
    no-op by user decision; re-enabling it covers this service too).
  - Errors are `lib.errors` with fixed messages; any user-visible text
    passes `redact_secrets`.
  - Nothing here writes except `bulk_commit` (known_titles only, deduped).

Paid-engine spending: see PAID_ENGINE_FUNCTIONS. They spend only when the
chosen engine is not free (`engine_registry.is_free_engine`).
"""
import logging
import threading
import uuid
from typing import Optional

import background_jobs
from jobs import job_launch
from bulk import bulk_import
import db
import metadata_lookup
import navigator
from sources import title_library
from engine_backends import engine_registry
from engine_backends import shared as engine_shared
from engine_backends import paid_calls
from services import discover_catalog_service as _catalog
from services import (engine_failure_service, metadata_service, ownership_service, safe_fetch, settings_service,
                      translate_service)
from lib.errors import (
    DependencyUnavailableError,
    InvalidInputError,
    MissingKeyError,
    RateLimitedError,
    UnsupportedOperationError,
)

DEFAULT_ENGINE = metadata_service.DEFAULT_ENGINE
MAX_QUERY_LEN = _catalog.MAX_QUERY_LEN
MAX_URL_LEN = 2000
MAX_BULK_URLS = 10
MAX_COMMIT_ENTRIES = 500
MAX_GOAL_LEN = 500
# Pasted listing text (DI07 manual fallback). Only the first 12,000
# characters reach the engine (bulk_import.extract_listing_entries_llm).
MAX_PASTED_LISTING_CHARS = 200_000
MAX_LABELS = 150
TARGET_LANGUAGES = ("English", "Vietnamese", "Chinese", "Japanese", "Korean")

BULK_JOB_ID = "discover_bulk_extract"
NAV_JOB_ID = "discover_navigation_help"

# Functions that call an LLM engine (and so may spend on a paid one).
PAID_ENGINE_FUNCTIONS = ("translate_query", "import_suggestion", "bulk_extract",
                         "bulk_extract_pasted", "navigation_help")

_SUGGEST_FIELDS = ("title_en", "title_zh", "author", "studio", "director",
                   "voice_actors", "summary")
_ENTRY_CAPS = {"title": 300, "author": 300, "tags": 500, "source_url": MAX_URL_LEN}
_ENGINE_FAILED = "The AI engine could not complete this request."
log = logging.getLogger(__name__)

_TERMS_BLOCKED = "This site's recorded terms do not allow automatic reading."
_JOB_BUSY = "A {} is already running. Wait for it to finish."
_start_lock = threading.Lock()


def _redact(text) -> str:
    return engine_shared.redact_secrets(text or "")


# ----- engine ---------------------------------------------------------------

def allowed_engines() -> list:
    return [e for e, cls in engine_registry.ENGINES.items()
            if getattr(cls, "supports_reference", False)]


def _check_engine(engine_name) -> str:
    engine_name = engine_name or DEFAULT_ENGINE
    allowed = allowed_engines()
    if not isinstance(engine_name, str) or engine_name not in allowed:
        raise InvalidInputError("That engine cannot be used here.", details={"allowed": allowed})
    return engine_name


def _build_engine(engine_name: str):
    """Server-side key resolution. The key stays inside the engine object."""
    if engine_name == "ollama":
        return engine_registry.get_engine(
            "ollama", "local", base_url=settings_service.ollama_url())
    if engine_name in engine_registry.FREE_ENGINES:
        return engine_registry.get_engine(engine_name, None)
    api_key = translate_service.resolve_api_key(engine_name)
    if not api_key:
        raise MissingKeyError(engine_name)
    return engine_registry.get_engine(
        engine_name, api_key, free_tier=bool(settings_service.get("gemini_free_tier")))


def _metered(engine, operation: str):
    """Logs every request of this block to the usage log, failed ones too."""
    return paid_calls.logged_calls(engine, operation)


# ----- input checks ---------------------------------------------------------

def _check_text(name, value, cap, required=True) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value) > cap:
        raise InvalidInputError(f"{name} must be text of at most {cap} characters.")
    value = value.strip()
    if required and not value:
        raise InvalidInputError(f"{name} is required.")
    return value


def _check_url(url) -> str:
    url = _check_text("url", url, MAX_URL_LEN)
    if not url.lower().startswith(("http://", "https://")):
        raise InvalidInputError("url must be a valid http:// or https:// address.")
    return url


def _check_terms(url: str):
    from sources import ladder
    try:
        ladder.check_terms("discover", url=url)
    except ladder.TermsProhibited:
        raise UnsupportedOperationError(_TERMS_BLOCKED) from None


def _fetch(url: str) -> safe_fetch.FetchResult:
    _check_terms(url)
    return safe_fetch.fetch_public_text(url)


# ----- sync helpers ---------------------------------------------------------

def translate_query(q, engine_name: Optional[str] = None) -> dict:
    """Button-driven only. A query that already has Chinese characters is
    returned as-is without building an engine (no spend)."""
    q = _check_text("q", q, MAX_QUERY_LEN)
    engine_name = _check_engine(engine_name)
    if any("一" <= ch <= "鿿" for ch in q):
        return {"query": q, "translated": q, "engine": engine_name}
    engine = _build_engine(engine_name)
    from services import translate_run_service   # lazy: heavy import
    translate_run_service.refuse_when_cap_spent(
        engine_name, bool(settings_service.get("gemini_free_tier")), getattr(engine, "model", None))
    try:
        with _metered(engine, "discover_translate_query"):
            translated = title_library.translate_query_to_zh(q, engine)
    except Exception as e:
        raise engine_failure_service.engine_failure(e, engine_name, _ENGINE_FAILED) from None
    translated = _redact(translated if isinstance(translated, str) else q)[:MAX_QUERY_LEN]
    return {"query": q, "translated": translated or q, "engine": engine_name}


def baihehub_search(q) -> dict:
    """Fixed host (title_library.BAIHEHUB_API) with its existing timeouts.
    No results -> an empty list plus the human search link."""
    q = _check_text("q", q, MAX_QUERY_LEN)
    try:
        found = title_library.search_baihehub(q) or []
    except Exception as exc:
        log.warning("baihehub search failed: %s", _redact(str(exc)))
        raise DependencyUnavailableError(
            "baihehub search is unavailable right now. Try again in a moment, or search on the baihehub site yourself.") from None
    results = [{"title": _redact(str(r.get("title") or ""))[:300],
                "url": str(r.get("url") or "")[:MAX_URL_LEN],
                "snippet": _redact(str(r.get("snippet") or ""))[:200]}
               for r in found if isinstance(r, dict)]
    return {"results": results, "fallback_url": title_library.search_url_fallback(q)}


def import_suggestion(url, engine_name: Optional[str] = None) -> dict:
    """Fetch statically, extract bibliographic fields, return a suggestion.
    Writes nothing; the client applies it through the catalog create route."""
    url = _check_url(url)
    engine_name = _check_engine(engine_name)
    engine = _build_engine(engine_name)
    page = _fetch(url)
    if page.needs_manual or not page.text.strip():
        return {"suggestion": {}, "found": False, "needs_manual": True,
                "message": _redact(page.message)}
    try:
        with _metered(engine, "discover_import_suggestion"):
            found = metadata_lookup.extract_metadata_llm(page.text, engine)
    except Exception as e:
        raise engine_failure_service.engine_failure(e, engine_name, _ENGINE_FAILED) from None
    suggestion = {k: _redact(v.strip()) for k, v in (found or {}).items()
                  if k in _SUGGEST_FIELDS and isinstance(v, str) and v.strip()}
    if suggestion:
        suggestion["source_url"] = engine_shared.safe_url(url)
    return {"suggestion": suggestion, "found": bool(suggestion), "needs_manual": False,
            "message": "" if suggestion else "Read the page but found no metadata in it."}


# ----- jobs -----------------------------------------------------------------

def _start(job_id: str, label: str, target, *args) -> dict:
    with _start_lock:
        if background_jobs.is_running(job_id):
            raise RateLimitedError(_JOB_BUSY.format(label))
        if not job_launch.start_job(job_id, target, job_id, *args,
                                         description=label.capitalize(), line_fields=()):
            raise RateLimitedError(_JOB_BUSY.format(label))
    return {"job_id": job_id, "started": True}


IDLE_JOB = {"job_id": "", "status": "idle", "progress": 0.0, "message": "", "result": None}


def _job_result(job_id: str, principal=None) -> dict:
    """No run in this process yet is the normal first answer, not an error:
    status "idle". Another user's run of this shared job id looks the same
    so it never leaks."""
    status = background_jobs.get_status(job_id)
    if status is None or not ownership_service.can_see_job(principal, job_id,
                                                           status.get("owner_user_id")):
        return dict(IDLE_JOB)
    return {"job_id": job_id, "status": status.get("status"),
            "progress": status.get("progress") or 0.0,
            "message": _redact(status.get("message")),
            "result": _public_result(status.get("result"))}


def _public_result(result):
    """A job result as returned to a client: keys starting with "_" hold
    server-only data (the full source URLs) and are dropped."""
    if not isinstance(result, dict):
        return result
    return {k: v for k, v in result.items() if not str(k).startswith("_")}


def _clean_entry(e) -> Optional[dict]:
    if not isinstance(e, dict):
        return None
    title = e.get("title")
    if not isinstance(title, str) or not title.strip():
        return None
    out = {}
    for k in ("title", "author", "tags"):
        v = e.get(k)
        out[k] = _redact(v.strip() if isinstance(v, str) else "")[:_ENTRY_CAPS[k]]
    out["has_audio_drama"] = e.get("has_audio_drama") is True
    return out


def _run_bulk_extract(job_id, urls, source_label, engine):
    with _metered(engine, "discover_bulk_extract"):
        _extract_pages(job_id, urls, source_label, engine)


def _extract_pages(job_id, urls, source_label, engine):
    rows, entries, seen, full_urls = [], [], set(), {}
    run = uuid.uuid4().hex[:12]   # ids from an earlier run never match this one's
    stopped = {}
    for i, url in enumerate(urls):
        if background_jobs.is_cancel_requested(job_id):
            # Said in the result, not by raising: the pages read so far stay on offer.
            stopped = {"failed_reason": "cancelled"}
            break
        row = {"url": engine_shared.safe_url(url), "ok": False, "needs_manual": False, "count": 0, "message": ""}
        try:
            page = _fetch(url)
            if page.needs_manual or not page.text.strip():
                row.update(needs_manual=True, message=_redact(page.message))
            else:
                found = bulk_import.extract_listing_entries_llm(
                    page.text, engine, source_name=source_label)
                for raw in found or []:
                    e = _clean_entry(raw)
                    if e is None or e["title"] in seen:
                        continue
                    seen.add(e["title"])
                    e["entry_id"] = f"{run}-{len(entries)}"
                    e["source_url"] = engine_shared.safe_url(url)      # display only
                    full_urls[e["entry_id"]] = url          # what commit stores
                    entries.append(e)
                    row["count"] += 1
                row["ok"] = row["count"] > 0
                row["message"] = "" if row["ok"] else "Read the page but found no titles in it."
        except (InvalidInputError, UnsupportedOperationError, DependencyUnavailableError) as err:
            row["message"] = _redact(err.message)
        except Exception:
            row["message"] = _ENGINE_FAILED
        rows.append(row)
        background_jobs.update_progress(job_id, (i + 1) / len(urls),
                                        f"Read {i + 1} of {len(urls)} pages")
    background_jobs.set_result(job_id, {**stopped, "entries": entries, "pages": rows,
                                        "source_label": source_label,
                                        "_source_urls": full_urls})


def _extracted_source_urls() -> dict:
    """entry_id -> full source URL from the current bulk-extract result
    (this process only; empty if none)."""
    status = background_jobs.get_status(BULK_JOB_ID) or {}
    result = status.get("result")
    urls = result.get("_source_urls") if isinstance(result, dict) else None
    return dict(urls) if isinstance(urls, dict) else {}


def bulk_extract(urls, source_label="", engine_name: Optional[str] = None) -> dict:
    """Job: fetch each listing page (static only) and extract catalog
    entries. Result: {"entries", "pages": per-URL status, "source_label"}.
    One URL failing never stops the rest. Writes nothing."""
    if not isinstance(urls, list) or not urls:
        raise InvalidInputError("urls must be a non-empty list.")
    if len(urls) > MAX_BULK_URLS:
        raise InvalidInputError(f"At most {MAX_BULK_URLS} URLs per run.")
    clean = []
    for u in urls:
        u = _check_url(u)
        if u not in clean:
            clean.append(u)
    source_label = _check_text("source_label", source_label, 100, required=False)
    engine_name = _check_engine(engine_name)
    engine = _build_engine(engine_name)
    return _start(BULK_JOB_ID, "bulk listing extraction", _run_bulk_extract,
                  clean, source_label, engine)


PASTED_PAGE_LABEL = "Pasted text"


def _run_bulk_extract_pasted(job_id, text, source_label, engine):
    run = uuid.uuid4().hex[:12]
    row = {"url": PASTED_PAGE_LABEL, "ok": False, "needs_manual": False, "count": 0,
           "message": ""}
    entries, seen, full_urls = [], set(), {}
    background_jobs.update_progress(job_id, 0.1, "Reading the pasted text")
    try:
        with _metered(engine, "discover_bulk_extract"):
            found = bulk_import.extract_listing_from_text(text, engine, source_name=source_label)
        for raw in found or []:
            e = _clean_entry(raw)
            if e is None or e["title"] in seen:
                continue
            seen.add(e["title"])
            e["entry_id"] = f"{run}-{len(entries)}"
            e["source_url"] = ""
            full_urls[e["entry_id"]] = ""       # pasted: no page URL to store
            entries.append(e)
            row["count"] += 1
        row["ok"] = row["count"] > 0
        row["message"] = "" if row["ok"] else "Found no titles in the pasted text."
    except (InvalidInputError, UnsupportedOperationError, DependencyUnavailableError) as err:
        row["message"] = _redact(err.message)
    except Exception:
        row["message"] = _ENGINE_FAILED
    background_jobs.update_progress(job_id, 1.0, "Read the pasted text")
    background_jobs.set_result(job_id, {"entries": entries, "pages": [row],
                                        "source_label": source_label,
                                        "_source_urls": full_urls})


def bulk_extract_pasted(text, source_label="", engine_name: Optional[str] = None) -> dict:
    """The manual fallback for listings a plain fetch can't read: extract
    catalogue entries from listing text the person copied from their
    browser. Same job and result shape as bulk_extract (one "page", no
    source URL), so the same review and bulk_commit follow. Fetches and
    writes nothing."""
    if not isinstance(text, str) or not text.strip():
        raise InvalidInputError("Paste the listing text first.")
    if len(text) > MAX_PASTED_LISTING_CHARS:
        raise InvalidInputError(
            f"The pasted text is too long (at most {MAX_PASTED_LISTING_CHARS:,} characters).")
    source_label = _check_text("source_label", source_label, 100, required=False)
    engine_name = _check_engine(engine_name)
    engine = _build_engine(engine_name)
    return _start(BULK_JOB_ID, "bulk listing extraction", _run_bulk_extract_pasted,
                  text, source_label, engine)


def bulk_extract_result(principal=None) -> dict:
    return _job_result(BULK_JOB_ID, principal)


def bulk_commit(entries, source_label="", principal=None) -> dict:
    """Insert reviewed entries into known_titles. Skips entries whose title
    or source_url is already in the catalog (or repeated in this batch).
    Each entry is validated by the catalog service's own rules.

    An entry with `entry_id` (from the bulk-extract result) is stored with
    the full source URL the server kept for it; the client's `source_url`
    for it is ignored, because the result only shows scheme+host+path
    (a `?id=` that identifies a book must survive to storage and dedupe).
    An unknown entry_id (another extraction replaced the result, or a
    restart) is 422. An entry without one is a manual entry: its
    source_url is stored as sent."""
    if not isinstance(entries, list) or not entries:
        raise InvalidInputError("entries must be a non-empty list.")
    if len(entries) > MAX_COMMIT_ENTRIES:
        raise InvalidInputError(f"At most {MAX_COMMIT_ENTRIES} entries per commit.")
    source_label = _check_text("source_label", source_label, 100, required=False) or "manual"
    server_urls = _extracted_source_urls()
    existing = db.list_known_titles()
    titles = {(r.get("title_original") or "").strip() for r in existing} - {""}
    urls = {(r.get("source_url") or "").strip() for r in existing} - {""}
    prepared = []
    for e in entries:
        if not isinstance(e, dict):
            raise InvalidInputError("Each entry must be an object.")
        fields = {
            "title_original": e.get("title"), "author": e.get("author") or "",
            "tags": e.get("tags") or "", "source_url": _commit_url(e, server_urls),
            "source_name": source_label,
            "language": e.get("language") or "zh",
            "media_type": "audio_drama" if e.get("has_audio_drama") is True else "novel",
        }
        for k in ("title_original", "author", "tags", "source_url"):
            if fields[k] is not None and not isinstance(fields[k], str):
                raise InvalidInputError(f"{k} must be text.")
        prepared.append(fields)
    # Refused as a whole, so a batch never stops half-added at the cap.
    _catalog.check_catalogue_room(principal, len(prepared))
    added, skipped = [], 0
    for fields in prepared:
        title = (fields["title_original"] or "").strip()
        url = fields["source_url"].strip()
        # A listing page URL is shared by every entry from it; dedup by URL
        # only when it is unique to one catalog row (a detail-page URL).
        if title in titles or (url and url in urls and _url_is_detail(url, prepared)):
            skipped += 1
            continue
        added.append(_catalog.create_title(dict(fields, title_original=title), principal)["id"])
        titles.add(title)
        if url:
            urls.add(url)
    return {"added": len(added), "skipped": skipped, "ids": added}


def _commit_url(entry: dict, server_urls: dict):
    entry_id = entry.get("entry_id")
    if entry_id is None:
        return entry.get("source_url") or ""
    if not isinstance(entry_id, str) or entry_id not in server_urls:
        raise InvalidInputError("That extracted entry is no longer available; "
                                "run the extraction again.")
    return server_urls[entry_id]


def _url_is_detail(url: str, prepared: list) -> bool:
    return sum(1 for f in prepared if f["source_url"].strip() == url) == 1


def _labels_from_text(text: str) -> list:
    """Short visible lines of the already-fetched page text (menu items,
    buttons, headings), deduped."""
    labels, seen = [], set()
    for ln in text.splitlines():
        ln = ln.strip()
        if ln and len(ln) <= 40 and ln not in seen:
            labels.append(ln)
            seen.add(ln)
        if len(labels) >= MAX_LABELS:
            break
    return labels


def _run_navigation_help(job_id, url, goal, target_language, engine):
    with _metered(engine, "discover_navigation"):
        _navigation_steps(job_id, url, goal, target_language, engine)


def _navigation_steps(job_id, url, goal, target_language, engine):
    result = {"labels": {}, "steps": "", "needs_manual": False, "message": ""}
    try:
        page = _fetch(url)
        if page.needs_manual:
            result.update(needs_manual=True, message=_redact(page.message))
        else:
            background_jobs.update_progress(job_id, 0.3, "Translating page labels")
            translated = navigator.translate_labels(
                _labels_from_text(page.text), target_language, engine) or {}
            result["labels"] = {_redact(str(k))[:40]: _redact(str(v))[:200]
                                for k, v in list(translated.items())[:MAX_LABELS]}
        background_jobs.update_progress(job_id, 0.7, "Writing steps")
        steps = navigator.generate_navigation_steps(
            url, goal, target_language, engine, translated_labels=result["labels"] or None)
        result["steps"] = _redact(steps if isinstance(steps, str) else "")[:20_000]
    except (InvalidInputError, UnsupportedOperationError, DependencyUnavailableError) as err:
        result["message"] = _redact(err.message)
    except Exception:
        result["message"] = _ENGINE_FAILED
    background_jobs.set_result(job_id, result)
    background_jobs.update_progress(job_id, 1.0, "Done")


def navigation_help(url, goal, target_language="English",
                    engine_name: Optional[str] = None) -> dict:
    """Job: static fetch, translate visible labels, then numbered steps
    (2+ LLM calls). Describes the site's own interface only."""
    url = _check_url(url)
    goal = _check_text("goal", goal, MAX_GOAL_LEN)
    if target_language not in TARGET_LANGUAGES:
        raise InvalidInputError("Unknown target_language.",
                                details={"allowed": list(TARGET_LANGUAGES)})
    engine_name = _check_engine(engine_name)
    engine = _build_engine(engine_name)
    return _start(NAV_JOB_ID, "navigation help", _run_navigation_help,
                  url, goal, target_language, engine)


def navigation_help_result(principal=None) -> dict:
    return _job_result(NAV_JOB_ID, principal)
