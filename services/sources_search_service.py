"""
services/sources_search_service.py -- Sources search and series/chapter
listing for the API (Discover/Sources/Live spec, slice S-3).

Both operations make paced network requests from this PC, so each runs as
a background job (defaults are a 3-8s gap plus occasional 30-90s session
breaks per source) and the caller polls `get_job_result`.

Inputs are source names, a search query and series ids only -- never URLs;
adapters build their own URLs. Everything returned is plain dicts with URLs
reduced to scheme+host+path and free text scrubbed of secrets and paths
(the helpers in services/sources_registry_service.py).

ToS/robots enforcement is OFF by user decision, but each
fetch still goes through `ladder.check_terms(...)` (registry.multi_search
calls it per source; the series job calls it before fetching), so turning
that one function back on covers the API too.

Results live only in this process's in-memory job table
(`background_jobs.get_status(...)["result"]`): after a restart, or from
another process, `get_job_result` answers 404.
"""

import dataclasses
import threading

import applog
import background_jobs
from jobs import job_launch
from services import ownership_service, sources_cover_service, sources_list_cache, title_alias_service
from lib.errors import (ConflictError, DependencyUnavailableError,
                                     InvalidInputError, NotFoundError, RateLimitedError,
                                     ServiceError, UnsupportedOperationError)
from services.sources_extension_service import require_not_extension_only
from services.sources_registry_service import (require_source, scrub, scrub_any, safe_url,
                                               visible_tracked_keys)
from sources import (base, chapter_order, extension_marker, generic_import, health, ladder,
                     query_variants, registry, store)
from sources.http_transport import Cancelled, ResponseRefused
from sources.models import (ChallengeDetected, ContentHidden, FailureReason, NotSupportedError,
                            SourceError, SourceUnavailable, TermsProhibited)

# One quick retry for a dropped connection, and a shorter wait for an answer than the 20 s of a download.
BROWSE_MAX_RETRIES = 1
BROWSE_BACKOFF = 1.0
BROWSE_TIMEOUT = 8
SEARCH_JOB_ID = "sources_search"
# A source's Popular or Latest list, one at a time in the process like search.
BROWSE_JOB_ID = "sources_browse"
# Popular/Latest change slowly and a series' chapters only grow, so reopening one soon after costs the site nothing.
def _phone_covers(source: str) -> bool:
    """Whether the phone loads this source's covers itself (the PC's own request is turned away)."""
    return bool(getattr(registry.adapter_classes().get(source), "phone_covers", False))


_LIST_KEEP_SECONDS = 60
_SERIES_KEEP_SECONDS = 300
BROWSE_KINDS = ("popular", "latest")
MAX_BROWSE_PAGE = 50
SERIES_JOB_PREFIX = "sources_series_"
# Trying one source's stages (sources_stage_check_service), one run per source.
STAGE_CHECK_JOB_PREFIX = "sources_stagecheck_"
# Chapter import (S-4) and pasted-URL novel import (S-5), one per drama.
IMPORT_JOB_PREFIX = "sourceimport_"
# Paste-a-URL preview (S-5), one at a time in the process.
URL_PREVIEW_JOB_ID = "sources_url_preview"
# Saving chapters as CBZ files (sources_save_service), one at a time.
SAVE_JOB_ID = "sources_save"
# Finding a series on the other sources before a move (sources_migrate_search_service), one at a time.
MIGRATE_SEARCH_JOB_ID = "sources_migrate_search"
MAX_QUERY_LEN = 200
MAX_ID_LEN = 200


class JobFailed(Exception):
    """Raised by a job after it stored its structured error, so the job
    ends as "error" with an already-scrubbed message."""


# ---------------------------------------------------------------------------
# Error mapping
# ---------------------------------------------------------------------------

def _note_layout_change(source, message: str):
    """A stale selector is raised by the adapter after its fetch succeeded, so
    the HTTP client never sees it. Record it so the source's health shows it."""
    if not source:
        return
    try:
        health.record_failure(source, FailureReason.LAYOUT_CHANGED.value, message)
    except Exception:
        pass  # health is best-effort; the error view must still be returned


def error_view(exc, source: str | None = None) -> dict:
    """A SourceError (or anything else) as {status, code, message, details}."""
    exc = base.as_layout_change(exc) or exc
    msg = scrub(str(exc)) or type(exc).__name__
    from sources.browser_support import BROWSER_MISSING
    from sources.page_fetch_browser import BrowserNotFound
    if isinstance(exc, BrowserNotFound):
        return {"status": 503, "code": DependencyUnavailableError.code, "message": BROWSER_MISSING,
                "details": {"reason": "BROWSER_MISSING"}}
    if isinstance(exc, TermsProhibited):
        return {"status": 400, "code": UnsupportedOperationError.code, "message": msg,
                "details": {"reason": "TOS_PROHIBITED"}}
    if isinstance(exc, ContentHidden) and exc.reason == FailureReason.PURCHASE_REQUIRED:
        # Paid/app-only (e.g. Fanjiao), not the adult switch: the message says what to do.
        return {"status": 400, "code": UnsupportedOperationError.code, "message": msg,
                "details": {"reason": "PURCHASE_REQUIRED"}}
    if isinstance(exc, ContentHidden):
        return {"status": 400, "code": UnsupportedOperationError.code, "message": msg,
                "details": {"reason": "CONTENT_HIDDEN", "hint": "adult_toggle", "source": source}}
    if isinstance(exc, NotSupportedError):
        return {"status": 400, "code": UnsupportedOperationError.code, "message": msg,
                "details": {"reason": "NOT_SUPPORTED"}}
    if isinstance(exc, ChallengeDetected):
        return {"status": 409, "code": ConflictError.code, "message": msg,
                "details": {"reason": exc.reason.value, "handoff": True,
                            "open_url": safe_url(exc.url)}}
    if isinstance(exc, SourceUnavailable):
        # Every mirror or domain failed: the text lists their addresses.
        fixed = None if exc.retry_after else _FIXED_TEXT.get(health.category(exc.reason.value) or "")
        return {"status": 503, "code": DependencyUnavailableError.code, "message": fixed or msg,
                "details": {"reason": exc.reason.value, "retry_after": exc.retry_after}}
    if isinstance(exc, Cancelled):
        return {"status": 409, "code": ConflictError.code, "message": "Cancelled.",
                "details": {"reason": "CANCELLED"}}
    if isinstance(exc, ResponseRefused):
        status = exc.status if exc.status in _CLASS_BY_STATUS else 500
        return {"status": status, "code": _CLASS_BY_STATUS.get(status, ServiceError).code,
                "message": str(exc), "details": {"reason": "RESPONSE_REFUSED"}}
    if isinstance(exc, generic_import.NoContentFound):
        return {"status": 422, "code": InvalidInputError.code, "message": msg,
                "details": {"reason": "NO_CONTENT"}}
    if isinstance(exc, SourceError) and exc.reason == FailureReason.LAYOUT_CHANGED:
        _note_layout_change(source, msg)
        return {"status": 503, "code": DependencyUnavailableError.code, "message": msg,
                "details": {"reason": "LAYOUT_CHANGED"}}
    if isinstance(exc, SourceError) and exc.reason == FailureReason.NOT_FOUND:
        return {"status": 404, "code": NotFoundError.code, "message": msg,
                "details": {"reason": "NOT_FOUND"}}
    if isinstance(exc, SourceError) and exc.reason == FailureReason.SERVER_ERROR:
        return {"status": 503, "code": DependencyUnavailableError.code, "message": msg,
                "details": {"reason": "SERVER_ERROR"}}
    # A failed request's own text is its attempt line, which carries the
    # fetched URL; an adapter's message (no attempt) already says what to do.
    raw = isinstance(exc, SourceError) and exc.attempt is not None
    if isinstance(exc, SourceError) and exc.reason == FailureReason.RATE_LIMIT:
        return {"status": 429, "code": RateLimitedError.code,
                "message": _RATE_LIMITED if raw else msg, "details": {"reason": exc.reason.value}}
    category = health.category(exc.reason.value) if isinstance(exc, SourceError) else None
    if category in _FIXED_TEXT:
        return {"status": 503, "code": DependencyUnavailableError.code,
                "message": _FIXED_TEXT[category] if raw else msg,
                "details": {"reason": exc.reason.value}}
    if isinstance(exc, SourceError):
        return {"status": 500, "code": ServiceError.code, "message": msg,
                "details": {"reason": exc.reason.value}}
    return {"status": 500, "code": ServiceError.code,
            "message": f"{type(exc).__name__}: {msg}", "details": None}


_CLASS_BY_STATUS: dict[object, type[ServiceError]] = {
    400: UnsupportedOperationError, 404: NotFoundError, 409: ConflictError,
    422: InvalidInputError, 429: RateLimitedError, 503: DependencyUnavailableError}
_EMPTY_FIRST_PAGE = ("Nothing could be read from this list: the site may have blocked the request, moved "
                     "or changed its layout. Try again later.")
_RATE_LIMITED = "The site is limiting requests right now. Try again in a few minutes."
# By health category (sources.health): a plain reason for each failure kind.
_FIXED_TEXT = {
    "slow": "The site took too long to answer. Try again later.",
    "site_down": "The site could not be reached right now. Try again later.",
    "blocked": "The site refused access from this connection.",
    "needs_sign_in": "The site needs a sign-in or a purchase first.",
    "domains_unreachable": "None of this source's web addresses could be reached right now.",
}


def _raise_error_view(err: dict):
    cls = _CLASS_BY_STATUS.get(err.get("status"), ServiceError)
    raise cls(err.get("message") or "The source request failed.", details=err.get("details"))


# ---------------------------------------------------------------------------
# Input checks
# ---------------------------------------------------------------------------

def plain_text(value, what: str, max_len: int) -> str:
    text = str(value or "").strip()
    if not text:
        raise InvalidInputError(f"{what} is required.")
    if len(text) > max_len:
        raise InvalidInputError(f"{what} is too long (at most {max_len} characters).")
    low = text.lower()
    if "://" in low or low.startswith("www."):
        raise InvalidInputError(f"{what} must be a name or id, not a URL.")
    return text


def clean_series_id(value) -> str:
    """Adapters append a series id to their own base URL, and some urljoin
    it (52shuku), so "//other.host/x" would change the host. Refuse
    anything that could: a leading slash or backslash, backslashes, "@",
    ":", ".." segments, whitespace and control characters."""
    text = plain_text(value, "series_id", MAX_ID_LEN)
    if (text[0] in "/\\" or any(c in text for c in "\\@:") or ".." in text
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in text)):
        raise InvalidInputError("series_id must be a plain id.")
    return text


def enabled_source(name: str):
    cls = require_source(name)
    if not registry.is_enabled(name):
        raise UnsupportedOperationError("That source is switched off.")
    require_not_extension_only(name)
    return cls


def start_job(job_id: str, target, *args, description: str, run_settings: dict | None = None):
    # job_launch.start_job checks for a running or queued entry and
    # replaces a finished one under its own lock; clearing the old entry
    # here first could drop another request's run that started in between.
    if not job_launch.start_job(job_id, target, *args, description=description, run_settings=run_settings,
                                line_fields=()):
        raise ConflictError("A request like this is already running.",
                            details={"job_id": job_id})
    return {"job_id": job_id}


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

class _Recording:
    """Wraps an adapter for registry.multi_search so the exception behind
    each per-source failure is kept (multi_search itself keeps only text)."""

    def __init__(self, adapter, errors: dict, answered):
        self._a = adapter
        self._errors = errors
        self._answered = answered
        self.name = adapter.name

    def supports(self, method):
        return self._a.supports(method)

    def capabilities(self):
        return self._a.capabilities()

    def search(self, query):
        try:
            return self._a.search(query)
        except Exception as e:
            self._errors[self.name] = e
            raise
        finally:
            self._answered()


def entry_view(entry) -> dict:
    """One listed series (a SearchResult) as the pages show it."""
    return {"source": entry.source, "series_id": str(entry.series_id), "title": scrub(entry.title),
            "url": safe_url(entry.url), "cover_url": safe_url(entry.cover_url),
            "phone_cover": _phone_covers(entry.source)}


def ask_sources(job_id: str, accept, query: str, aliases, on_progress) -> tuple:
    """Searches every enabled source whose name `accept` allows: (registry.MultiSearchResult,
    {source: error view}, whether the job was cancelled). `on_progress(answered, asked)` is called
    before the first source is asked and as each one answers."""
    cancelled = lambda: background_jobs.is_cancel_requested(job_id)  # noqa: E731
    finished = threading.Event()
    # Once the answer is shown, a source still working stops at its next request instead of running on for a minute.
    adapters = [a for a in registry.enabled_adapters(cancel_check=lambda: cancelled() or finished.is_set())
                if accept(a.name)]
    raised, answers = {}, []
    plan = query_variants.plan_queries(adapters, query, aliases)

    def answered():
        answers.append(1)
        if not finished.is_set():
            on_progress(len(answers), len(plan))

    on_progress(0, len(plan))
    try:
        res = registry.multi_search(query, adapters=[_Recording(a, raised, answered) for a in adapters],
                                    queries=plan, aliases=aliases)
    finally:
        finished.set()
    was_cancelled = bool(cancelled())
    errors = {}
    for name, text in res.errors.items():
        exc = raised.get(name)
        if isinstance(exc, Cancelled) or (exc is None and was_cancelled):
            continue
        errors[name] = error_view(exc, name) if exc is not None else {
            "status": 500, "code": ServiceError.code, "message": scrub(text), "details": None}
    return res, errors, was_cancelled


def _search_job(job_id: str, query: str, names):
    marked = extension_marker.marked_sources()   # skipped quietly: a search can't read them
    owner_user_id = (background_jobs.get_status(job_id) or {}).get("owner_user_id")

    def on_progress(answered, asked):
        if not answered:
            background_jobs.update_progress(job_id, 0.1, f"Searching {asked} source(s)...")

    res, errors, was_cancelled = ask_sources(
        job_id, lambda name: name not in marked and (names is None or name in names), query,
        title_alias_service.stored_aliases(query, owner_user_id), on_progress)
    owner = sources_cover_service.owner_key(owner_user_id)
    for m in res.results:
        for e in m.entries:
            sources_cover_service.remember(owner, e.source, e.series_id, e.cover_url, e.url)
    background_jobs.set_result(job_id, {
        "kind": "search",
        "query": scrub(query),
        "cancelled": was_cancelled,
        "results": [{
            "title": scrub(m.title),
            "key": m.key,
            "sources": list(m.sources),
            "entries": [entry_view(e) for e in m.entries],
        } for m in res.results],
        "errors": errors,
        "per_source_counts": dict(res.per_source_counts),
        "per_source_seconds": dict(res.per_source_seconds),
    })


def _http_status(exc):
    attempt = exc.attempt if isinstance(exc, SourceError) else None
    return attempt.http_status if attempt else None


def start_search(query, sources=None) -> dict:
    """Starts the fixed-id `sources_search` job. 409 if one is running; a
    finished one is replaced. `sources` (names) limits the search to
    those enabled sources; unknown names are 404, switched-off ones 400."""
    query = plain_text(query, "The search text", MAX_QUERY_LEN)
    names = None
    if sources is not None:
        names = set()
        for n in sources:
            enabled_source(str(n))
            names.add(str(n))
        if not names:
            raise InvalidInputError("Pick at least one source, or leave the list out.")
    return start_job(SEARCH_JOB_ID, _search_job, SEARCH_JOB_ID, query, names,
                  description="Sources search")


def _browse_job(job_id: str, name: str, kind: str, page: int, filters: dict | None = None):
    cancelled = lambda: background_jobs.is_cancel_requested(job_id)  # noqa: E731
    adapter = registry.get_adapter(name, cancel_check=cancelled)
    adapter.allow_browser = False  # a list is read over plain HTTP; a browser tier is for what the person opens
    # The person watches a bare "Loading the list..." with nothing to do but wait, so a dead site must fail in
    # seconds, not after the usual 3 retries with 2, 4 and 8 s waits. The gap between requests is not touched.
    adapter.client.policy = dataclasses.replace(adapter.client.policy, max_retries=BROWSE_MAX_RETRIES,
                                                backoff_base=BROWSE_BACKOFF)
    adapter.client.timeout = BROWSE_TIMEOUT
    try:
        ladder.check_terms(name, adapter.capabilities())
        background_jobs.update_progress(job_id, 0.2, "Loading the list...")
        row_fn = getattr(adapter, kind)
        key = ("browse", name, kind, page, tuple(sorted((filters or {}).items())))
        rows = sources_list_cache.get(key)
        if rows is None:
            rows = row_fn(page, filters=filters) if filters and adapter.filter_schema() else row_fn(page)
            if not rows and page == 1 and not filters:
                # A first page with nothing on it is a block page, a moved address or a changed layout,
                # not "the end of the list"; it also must not be kept in the list cache.
                raise SourceError(_EMPTY_FIRST_PAGE, FailureReason.LAYOUT_CHANGED)
            sources_list_cache.put(key, rows, _LIST_KEEP_SECONDS)
    except Exception as e:
        err = error_view(e, name)
        # The error view hides the cause from the person; the log keeps its kind (never the address).
        applog.get_logger().warning("Browse %s %s failed: %s, reason %s, HTTP %s", name, kind, type(e).__name__,
                                    err["details"] and err["details"].get("reason"), _http_status(e))
        background_jobs.set_result(job_id, {"kind": "browse", "source": name, "list": kind, "page": page, "error": err})
        raise JobFailed(err["message"]) from None
    owner = sources_cover_service.owner_key((background_jobs.get_status(job_id) or {}).get("owner_user_id"))
    for r in rows:
        sources_cover_service.remember(owner, r.source, r.series_id, r.cover_url, r.url)
    background_jobs.set_result(job_id, {
        "kind": "browse", "source": name, "list": kind, "page": page,
        "entries": [entry_view(r) for r in rows],
    })


def start_browse(name: str, kind: str, page: int = 1, filters: dict | None = None) -> dict:
    """Starts the fixed-id `sources_browse` job: one page of a source's Popular or Latest list.
    404 for an unknown source, 400 when the source is switched off or has no such list."""
    cls = enabled_source(name)
    if kind not in BROWSE_KINDS:
        raise InvalidInputError("Pick popular or latest.")
    if not 1 <= int(page) <= MAX_BROWSE_PAGE:
        raise InvalidInputError(f"The page must be from 1 to {MAX_BROWSE_PAGE}.")
    if not cls().supports(kind):
        raise UnsupportedOperationError(f"That source has no {kind} list.")
    return start_job(BROWSE_JOB_ID, _browse_job, BROWSE_JOB_ID, name, kind, int(page), filters, description="Sources browse")


# ---------------------------------------------------------------------------
# Series and chapters
# ---------------------------------------------------------------------------

def _link_views(links) -> list:
    """A work's posted download links, for the person to open themselves
    (the app never fetches them): scheme+host+path only, so a `?pwd=` query
    is dropped -- the extraction code travels as its own field."""
    out = []
    for link in links or []:
        if not isinstance(link, dict):
            continue
        url = safe_url(link.get("url"))
        if url.startswith(("https://", "http://")):
            out.append({"label": scrub(str(link.get("label") or ""))[:80] or url,
                        "url": url, "password": scrub(str(link.get("password") or ""))[:40]})
    return out


def read_series(adapter, series_id: str, on_progress=lambda frac, text: None) -> dict:
    """A series' info and chapters as its site lists them, or as it did a few minutes ago. The
    caller sets `adapter.allow_browser` first."""
    ladder.check_terms(adapter.name, adapter.capabilities())
    # Keyed by where the request came from: a series read at the PC may include what a sign-in unlocks.
    key = ("series", adapter.name, series_id, bool(adapter.allow_browser))
    kept = sources_list_cache.get(key)
    if kept is None:
        on_progress(0.2, "Loading the series...")
        info = adapter.get_series(series_id) if adapter.supports("get_series") else None
        on_progress(0.6, "Loading the chapter list...")
        adapter.progress_cb = lambda frac, text: on_progress(0.6 + 0.35 * frac, text)
        chapters = chapter_order.reading_order(adapter, adapter.get_chapters(series_id))
        kept = info, chapters, getattr(adapter, "chapter_notice", "")
        # A short list is not kept: opening the series again should try for the full one.
        if not kept[2]:
            sources_list_cache.put(key, kept, _SERIES_KEEP_SECONDS)
    info, chapters, notice = kept
    return {
        "kind": "series",
        "source": adapter.name,
        "series_id": series_id,
        "info": None if info is None else {
            "title": scrub(info.title), "alt_titles": [scrub(t) for t in (info.alt_titles or [])],
            "url": safe_url(info.url), "cover_url": safe_url(info.cover_url),
            "authors": [scrub(a) for a in (info.authors or [])],
            "description": scrub(info.description), "genres": [scrub(g) for g in (info.genres or [])],
            "status": info.status, "content_type": info.content_type, "language": info.language,
            "links": _link_views(info.links),
        },
        "chapters": [{"chapter_id": str(c.chapter_id), "title": scrub(c.title),
                      "group": scrub(c.group or ""), "url": safe_url(c.url)} for c in chapters],
        # Set by an adapter whose list had to leave something out.
        "notice": scrub(notice or ""),
    }


def refuse_short_list(result: dict, what: str) -> None:
    """Raises when a read_series result left chapters out: recorded as all there is, the
    missing ones would later be announced and imported as new."""
    if result.get("notice"):
        raise ConflictError(f"{what}: {result['notice']}", details={"reason": "SHORT_LIST"})


def _series_job(job_id: str, name: str, series_id: str, local: bool = True):
    cancelled = lambda: background_jobs.is_cancel_requested(job_id)  # noqa: E731
    adapter = registry.get_adapter(name, cancel_check=cancelled)
    adapter.allow_browser = local  # no browser for a request not from this PC
    try:
        result = read_series(adapter, series_id,
                             lambda frac, text: background_jobs.update_progress(job_id, frac, text))
    except Exception as e:
        err = error_view(e, name)
        background_jobs.set_result(job_id, {"kind": "series", "source": name,
                                            "series_id": series_id, "error": err})
        raise JobFailed(err["message"]) from None
    background_jobs.set_result(job_id, result)


def start_series(name, series_id, local: bool = True) -> dict:
    """Starts `sources_series_<name>`: the series info plus its chapters in
    chapter_order.reading_order: the site's own order. `local` False (a request not
    from this PC) keeps an adapter from opening a browser."""
    name = str(name or "")
    cls = enabled_source(name)
    series_id = clean_series_id(series_id)
    if not cls().supports("get_chapters"):
        raise UnsupportedOperationError("This source can't list chapters.",
                                        details={"reason": "NOT_SUPPORTED"})
    job_id = SERIES_JOB_PREFIX + name
    # Start and record together, so a poll never pairs this run with the
    # previous run's series.
    with _IDENTITY_LOCK:
        started = start_job(job_id, _series_job, job_id, name, series_id, bool(local),
                         description=f"Sources series ({name})")
        _SERIES_IDENTITY[job_id] = (name, series_id)
    return started


# job_id -> (source, series_id) of the latest series run started here, so a
# running/queued poll can say which series it is for (ids only, no text).
# Written and read under _IDENTITY_LOCK together with the job status.
_SERIES_IDENTITY: dict = {}
_IDENTITY_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

def _is_ours(job_id: str, local: bool = False) -> bool:
    from services import sources_signin_service as signin
    from services import sources_tools_service as tools
    from services.chapter_check_service import CHECK_JOB_ID
    if job_id in (SEARCH_JOB_ID, BROWSE_JOB_ID, URL_PREVIEW_JOB_ID, SAVE_JOB_ID, MIGRATE_SEARCH_JOB_ID,
                  CHECK_JOB_ID) + tools.job_ids():
        return True
    if signin.is_pc_only_job(job_id):
        # Sign-in and tier-test outcomes are for the owner at the PC.
        return local
    for prefix in (SERIES_JOB_PREFIX, STAGE_CHECK_JOB_PREFIX):
        if job_id.startswith(prefix):
            return len(job_id) > len(prefix)
    return (job_id.startswith(IMPORT_JOB_PREFIX)
            and job_id[len(IMPORT_JOB_PREFIX):].isdigit())


def get_job_result(job_id, local: bool = False, principal=None) -> dict:
    """{job_id, status, progress, message, result}. A job that has not run
    in this process is the normal first answer: status "idle" (also for
    another user's run of a shared id, so it never leaks). 404 for an id
    that is not a Sources job, a PC-only sign-in/tier-test job asked for
    from another device, and an import into a drama the caller can't see;
    a failed job raises its mapped error (503 with retry_after, 409
    handoff, 400 terms/hidden/unsupported)."""
    job_id = str(job_id or "")
    if not _is_ours(job_id, local):
        raise NotFoundError("No such Sources job in this app session.")
    if (job_id.startswith(IMPORT_JOB_PREFIX)
            and not ownership_service.can_see_job(principal, job_id, None)):
        raise NotFoundError("No such Sources job in this app session.")
    with _IDENTITY_LOCK:
        status = background_jobs.get_status(job_id)
        started_for = _SERIES_IDENTITY.get(job_id)
    if not status or not ownership_service.can_see_job(principal, job_id,
                                                       status.get("owner_user_id")):
        return {"job_id": "", "status": "idle", "progress": 0.0, "message": "",
                "result": None}
    result = status.get("result")
    from services.chapter_check_service import CHECK_JOB_ID
    if job_id == CHECK_JOB_ID:
        result = _check_result_for(result, principal)
    elif job_id == MIGRATE_SEARCH_JOB_ID and isinstance(result, dict):
        # The chapter lists it read are for the move itself, and can run to thousands of rows.
        result = {k: v for k, v in result.items() if k != "opened"}
    if status.get("status") == "error":
        err = (result or {}).get("error") if isinstance(result, dict) else None
        _raise_error_view(err or {"status": 500, "message": scrub(status.get("error"))})
    done = status.get("status") == "done"
    out = {
        "job_id": job_id,
        "status": status.get("status"),
        "progress": status.get("progress"),
        "message": status.get("message"),
        "result": result if done else None,
    }
    if job_id.startswith(SERIES_JOB_PREFIX):
        ident = started_for
        if isinstance(result, dict) and result.get("source"):
            ident = (result.get("source"), result.get("series_id"))
        if ident:
            out["source"], out["series_id"] = ident
    elif job_id == MIGRATE_SEARCH_JOB_ID:
        out.update(status["run_settings"])
    return scrub_any(out)


def _check_result_for(result, principal):
    """A chapter check's result cut down to the series the caller tracks (all for the owner
    and admins)."""
    if not isinstance(result, dict):
        return result
    out = {k: v for k, v in result.items() if k not in ("by_series", "error_series")}
    keys = visible_tracked_keys(principal)
    if keys is None:
        return out
    titles = {r["title"] for r in store.list_tracked_series() if (r["source"], r["series_id"]) in keys}
    mine = [b for b in result.get("by_series") or [] if (b[0], b[1]) in keys]
    out["checked"], out["new"] = len(mine), sum(b[2] for b in mine)
    owners = result.get("error_series") or {}
    out["errors"] = {t: e for t, e in (result.get("errors") or {}).items()
                     if (tuple(owners[t]) in keys if t in owners else t in titles)}
    for key in ("queued", "saved", "extension_only"):
        if key in result:
            out[key] = [t for t in result[key] if t in titles]
    return out


def known_chapter_ids(series_result: dict) -> list:
    """Chapter ids to record as already known when a series starts being
    tracked from this fetched result, so the first check doesn't announce
    (or auto-import) the whole back catalogue. Accepts either the
    `get_job_result` payload or its inner `result`."""
    r = series_result or {}
    if isinstance(r.get("result"), dict):
        r = r["result"]
    if r.get("kind") != "series" or r.get("error") or not isinstance(r.get("chapters"), list):
        raise InvalidInputError("That isn't a finished series result.")
    seen, out = set(), []
    for c in r["chapters"]:
        cid = str((c or {}).get("chapter_id") or "")
        if cid and cid not in seen:
            seen.add(cid)
            out.append(cid)
    return out
