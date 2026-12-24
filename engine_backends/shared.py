"""Helpers every engine uses: usage totals, retry/backoff, secret redaction,
id-keyed request and parsing, content-moderation detection."""

import contextlib
import contextvars
from collections.abc import Callable
import json
import random
import re
import time
from typing import Optional

from lib import capped_body, http
from memory_headroom import HeadroomError
from translate.sentence_groups import render_grouped

from .line_text import build_numbered_lines
from .redaction import CJK_PUNCTUATION, redact_secrets, redact_sent_credentials
from .run_limits import charge_rate_limit_wait
from .translation_guard import RejectedReason, allowed_source_runs, unusable_reply


def _empty_usage() -> dict:
    return {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0}


def _add_usage(total: dict, usage: dict):
    for k in _empty_usage():
        total[k] = total.get(k, 0) + (usage.get(k) or 0)


def claude_usage(usage) -> dict:
    """A Claude response's usage in this app's shape. Claude's own
    input_tokens EXCLUDES cached tokens, so the whole prompt is the sum of
    all three input fields."""
    if usage is None:
        return _empty_usage()
    read = getattr(usage, "cache_read_input_tokens", 0) or 0
    write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    return {"input_tokens": (getattr(usage, "input_tokens", 0) or 0) + read + write,
            "output_tokens": getattr(usage, "output_tokens", 0) or 0,
            "cache_read_tokens": read, "cache_write_tokens": write}


def gemini_generate_request(model: str, api_key: str) -> tuple[str, dict]:
    """URL and headers for one generateContent call. The key goes in a header:
    a ``?key=`` query string would land in proxy logs and error messages."""
    return (f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            {"x-goog-api-key": api_key})


def gemini_usage(usage_metadata) -> dict:
    """Gemini's usageMetadata in this app's shape. cachedContentTokenCount
    (implicit or explicit cache hits) is already part of promptTokenCount.
    thoughtsTokenCount (reasoning) is billed as output but is not in
    candidatesTokenCount, so it is added here or spend and caps under-report."""
    u = usage_metadata or {}
    return {"input_tokens": u.get("promptTokenCount", 0) or 0,
            "output_tokens": (u.get("candidatesTokenCount", 0) or 0) + (u.get("thoughtsTokenCount", 0) or 0),
            "cache_read_tokens": u.get("cachedContentTokenCount", 0) or 0,
            "cache_write_tokens": 0}


# 503 and 529 (Anthropic's "overloaded") are the provider asking for a retry
# later, like 429. The SDK clients run with max_retries=0, so this is the only
# place those get a backoff.
_BACKOFF_STATUSES = (429, 503, 529)


def _is_rate_limit_error(e: Exception) -> bool:
    """Detects rate-limit and overloaded responses across different SDK
    styles (Anthropic, OpenAI-compatible, raw requests) so backoff only
    kicks in for the specific errors where waiting actually helps -- not for
    genuine failures like a bad API key or malformed request."""
    status = getattr(e, "status_code", None)
    resp = getattr(e, "response", None)
    if resp is not None:
        status = status or getattr(resp, "status_code", None)
    if status in _BACKOFF_STATUSES:
        return True
    cls_name = type(e).__name__.lower()
    if "ratelimit" in cls_name or "rate_limit" in cls_name:
        return True
    # Text match only when no HTTP status was reported: a known non-429
    # status (or an unrelated number such as "4290 lines") isn't a rate limit.
    if status is None and re.search(r"(?<!\d)429(?!\d)", str(e)):
        return True
    return False


class TranslationCancelled(Exception):
    """A wait was cut short because the running job was cancelled."""


class LLMTaskTimeout(RuntimeError):
    """A bounded AI call passed its total deadline."""


class FreeTierDailyLimitReached(RuntimeError):
    """The free-tier daily request limit is used up; waiting it out would
    take hours, so the run stops instead."""


def stops_translate_run(exc) -> bool:
    """Whether a batch error ends the whole translate run: after a timeout the
    abandoned request may still be running, a used-up quota or memory reserve
    fails every later batch too, and an engine marks its own such errors
    with stops_run."""
    return (isinstance(exc, (FreeTierDailyLimitReached, HeadroomError, LLMTaskTimeout))
            or getattr(exc, "stops_run", False) is True)


# Set by translate_lines_with_engine for the duration of a run so the
# backoff/throttle waits below can notice a cancel without every engine
# call having to thread a callback through.
_cancel_check_var: contextvars.ContextVar[Callable[[], bool] | None] = contextvars.ContextVar(
    "translate_cancel_check", default=None)
# Same idea for the retry-wait notice: Reflect passes retry inside
# call_llm_json's own call_with_backoff, below any hook the pipeline could
# pass explicitly.
_backoff_wait_var: contextvars.ContextVar[Callable[[float, int, int], None] | None] = contextvars.ContextVar(
    "translate_backoff_wait", default=None)
# Replies already paid for, by engine then line id. A retry of the whole
# translate_batch call (call_with_backoff) otherwise re-sends, and re-bills, the
# sub-requests that had finished before a later one failed.
_answered_var: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "translate_answered", default=None)
_SLEEP_SLICE_SECONDS = 0.5


@contextlib.contextmanager
def keep_answers_across_retries():
    """Within this block, translations a request already returned survive a
    retry of the surrounding call. Wrap exactly one call_with_backoff, for one
    set of lines: the ids are only unique within it."""
    token = _answered_var.set({})
    try:
        yield
    finally:
        _answered_var.reset(token)
# Longest free-tier throttle wait (RPM/TPM windows are 60 s) worth sleeping
# through; anything longer is the daily limit.
_MAX_THROTTLE_WAIT_SECONDS = 120.0


def _cancellable_sleep(seconds: float):
    """time.sleep in short slices; raises TranslationCancelled as soon as
    the run's cancel check reports a cancel."""
    check = _cancel_check_var.get()
    if check is None:
        time.sleep(seconds)
        return
    remaining = seconds
    while remaining > 0:
        if check():
            raise TranslationCancelled("cancelled")
        step = min(_SLEEP_SLICE_SECONDS, remaining)
        time.sleep(step)
        remaining -= step
    if check():
        raise TranslationCancelled("cancelled")


def _jitter() -> float:
    """1.0 to 1.25: parallel jobs hit by one rate limit must not retry in step."""
    return 1.0 + random.random() * 0.25


def _retry_after_seconds(e: Exception) -> float:
    """The provider's own Retry-After wait in seconds, 0 when absent or not a number."""
    headers = getattr(getattr(e, "response", None), "headers", None)
    try:
        return max(0.0, float(headers.get("retry-after"))) if headers else 0.0
    except (TypeError, ValueError, AttributeError):
        return 0.0


def call_with_backoff(fn, max_retries: int = 5, base_delay: float = 2.0, max_delay: float = 60.0,
                      on_wait=None):
    """Runs fn() with retry logic:
    - Rate-limit errors get exponential backoff (2s, 4s, 8s, ... capped
      at max_delay) up to max_retries -- these are expected/recoverable,
      so it's worth waiting them out rather than giving up.
    - Other errors get exactly one quick retry (covers a transient
      network blip) before being raised -- so a genuinely broken
      request (bad key, malformed input) fails fast instead of
      retrying pointlessly for a minute.

    on_wait: optional callable (delay_seconds, next_attempt, max_retries)
    invoked just before each retry sleep, so a caller can show a long wait
    as "waiting to retry" instead of a hang. It gets numbers only, never the
    exception, so nothing from an error body can reach a job message.
    """
    last_exception = None
    non_rate_limit_retried = False
    on_wait = on_wait or _backoff_wait_var.get()
    for attempt in range(max_retries):
        try:
            return fn()
        except Exception as e:
            last_exception = e
            # A refused local load repeats identically; retrying only delays the message.
            # A deadline has already waited as long as the call may; a retry would
            # bill a second request while the abandoned one may still be running.
            # An over-cap or too-slow reply was already billed; a quick retry bills it twice.
            # So was a provider's content block, and the same text is blocked again; the
            # translate pipeline halves a blocked batch itself.
            if (isinstance(e, (TranslationCancelled, ProviderResponseTooLarge, ContentModerationBlocked))
                    or stops_translate_run(e)):
                raise
            if getattr(e, "_fallback_chain_exhausted", False) and _is_rate_limit_error(e):
                # FallbackEngine already retried and tried every engine.
                raise
            if _is_rate_limit_error(e):
                if attempt == max_retries - 1:
                    raise  # a wait before the final raise only delays the error
                delay = max(min(base_delay * (2 ** attempt) * _jitter(), max_delay),
                            min(_retry_after_seconds(e), max_delay))
                charge_rate_limit_wait(delay)
                if on_wait:
                    on_wait(delay, attempt + 2, max_retries)
                _cancellable_sleep(delay)
                continue
            elif not non_rate_limit_retried:
                non_rate_limit_retried = True
                if on_wait:
                    on_wait(1, attempt + 2, max_retries)
                _cancellable_sleep(1)
                continue
            else:
                raise
    if last_exception is None:
        raise ValueError("max_retries must be at least 1")
    raise last_exception


# Far above any real non-streamed reply (a whole batch's output tokens are a
# few hundred KB of JSON), yet a broken or hostile endpoint can't fill memory.
PROVIDER_RESPONSE_MAX_BYTES = 16 * 1024 * 1024


_ERROR_BODY_DEFAULT_BYTES = 4096


class ProviderResponseTooLarge(RuntimeError):
    """A provider's reply was over its byte cap or took too long to read."""


def read_json_capped(resp, deadline_seconds: float, cap_bytes: int = PROVIDER_RESPONSE_MAX_BYTES,
                     make_error=None):
    """The JSON body of a `stream=True` requests response, read through
    lib.capped_body. A non-2xx status raises requests.HTTPError, as
    raise_for_status does, without reading the body."""
    if not resp.ok:
        resp.close()
        resp.raise_for_status()
    make_error = make_error or (lambda: ProviderResponseTooLarge(
        "The provider's reply was too large or too slow to read."))
    return json.loads(capped_body.read_capped(resp, cap_bytes, deadline_seconds, make_error))


class _ErrorResponse:
    """What `_is_rate_limit_error` and callers read from `HTTPError.response`."""

    def __init__(self, resp, sent_headers):
        from requests.structures import CaseInsensitiveDict
        self.status_code = resp.status
        self.headers = CaseInsensitiveDict(resp.headers)
        self.text = redact_secrets(redact_sent_credentials(resp.text(), sent_headers))
        self.ok = False


PROVIDER_UNREACHABLE = "The provider could not be reached."
PROVIDER_REDIRECTED = "The provider answered with a redirect, which is not followed."


class ProviderRedirected(http.FetchError):
    """A vendor endpoint answered 3xx. Unlike a transport blip it repeats
    identically, so the fallback chain switches engines instead of retrying."""


def _error_detail(body: bytes) -> str:
    """The server's own words in an error body, or "". OpenAI's shape is {"error": {"message":
    ...}}; servers that copy its API also send {"error": "..."}, {"message": ...} or
    {"detail": ...}, and Google's puts OpenAI's shape in a list."""
    try:
        data = json.loads(body)
        if isinstance(data, list):
            data = data[0]
        error = data.get("error")
        found = ((error.get("message") if isinstance(error, dict) else error)
                 or data.get("message") or data.get("detail"))
    except Exception:
        return ""
    return found if isinstance(found, str) else ""


def provider_error(resp: http.Response, label: str, sent_headers: Optional[dict] = None,
                   with_detail: bool = True):
    """The requests.HTTPError for a provider's error reply. Its text names the status and,
    with_detail, quotes the provider, without the credentials that were sent."""
    import requests
    detail = (redact_secrets(redact_sent_credentials(_error_detail(resp.body), sent_headers))[:300]
              if with_detail else "")
    return requests.HTTPError(f"{label} returned HTTP {resp.status}" + (f": {detail}" if detail else ""),
                              response=_ErrorResponse(resp, sent_headers))


def post_json(url: str, payload: dict, *, timeout: float | tuple[float, float],
              headers: Optional[dict] = None, label: str = "The provider",
              error_detail_bytes: Optional[int] = None, guard=None, trust_env: bool = True):
    """POST `payload` as JSON through lib.http and return (parsed reply, headers).

    The URL is a vendor endpoint or an address only the PC owner can set, so a
    `guard` (see lib.http) is the caller's choice; redirects are never followed
    (a key header must never leave its origin). The exception types are the ones
    `call_with_backoff` keys on: a non-2xx reply is a requests.HTTPError carrying
    the status (429/503/529 back off, anything else gets one quick retry), a reply
    over the cap or past the deadline is ProviderResponseTooLarge, and a transport
    failure is a lib.http.FetchError with fixed text (transient for
    fallback.py); a redirect is the ProviderRedirected subclass (not transient).
    Only an HTTPError quotes the provider, and only with `error_detail_bytes`;
    provider_error takes the key in `headers` out of it.
    """
    longest = max(timeout) if isinstance(timeout, tuple) else timeout
    try:
        resp = http.post(url, timeout=timeout, max_bytes=PROVIDER_RESPONSE_MAX_BYTES, guard=guard,
                         allow_redirects=False, trust_env=trust_env,
                         deadline=2 * longest, headers=headers, json=payload,
                         max_error_bytes=error_detail_bytes or _ERROR_BODY_DEFAULT_BYTES)
    except (http.ResponseTooLarge, http.ResponseTooSlow):
        raise ProviderResponseTooLarge("The provider's reply was too large or too slow to read.") from None
    except http.FetchError:
        raise http.FetchError(PROVIDER_UNREACHABLE) from None
    if resp.status >= 400:
        raise provider_error(resp, label, headers, with_detail=bool(error_detail_bytes))
    if resp.status >= 300:  # redirects are not followed, so there is no reply to read
        raise ProviderRedirected(PROVIDER_REDIRECTED)
    from requests.structures import CaseInsensitiveDict
    return json.loads(resp.body), CaseInsensitiveDict(resp.headers)


_URL_IN_TEXT = re.compile(r"https?://[^\s\"'<>)\]]+", re.IGNORECASE)


def safe_url(url) -> str:
    """scheme + host + path only: no query, fragment or userinfo (a source
    URL can carry a signed token). Anything unparsable gives ""."""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(str(url or "").strip())
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not host:
        return ""
    return f"{parts.scheme}://{host}{port}{parts.path}"


# A path segment that looks like a credential (a long random run, or a
# Telegram-style bot<id>:<key>), e.g. a path-signed CDN or bot file link.
_BOT_TOKEN_SEGMENT = re.compile(r"^bot\d+:.+$")
_SEGMENT_PART = re.compile(r"[^A-Za-z0-9]+")


def _random_part(part: str) -> bool:
    """Digits mixed with letters, or a capital after the first letter. A
    slug's words are lowercase or Capitalised and its numbers stand alone."""
    has_alpha = any(c.isalpha() for c in part)
    return ((has_alpha and any(c.isdigit() for c in part))
            or (any(c.isupper() for c in part[1:]) and any(c.islower() for c in part)))


def _segment_holds_secret(segment: str) -> bool:
    if _BOT_TOKEN_SEGMENT.match(segment):
        return True
    parts = [p for p in _SEGMENT_PART.split(segment) if p]
    random_parts = [p for p in parts if _random_part(p)]
    # A key-like prefix alone also matches slugs (sk-ii-skincare-review).
    if redact_secrets(segment) != segment and random_parts:
        return True
    # Short ids (an 11-char video id) are not secrets; a long one is when it
    # holds an unbroken run no slug word reaches (hex, a JWT) or is mostly
    # random-looking pieces (base64url split on - and _).
    if len(segment) < 20:
        return False
    return (any(len(p) >= 32 for p in parts)
            or any(len(p) >= 16 for p in random_parts)
            or 2 * sum(map(len, random_parts)) >= sum(map(len, parts)))


# A credential also shows up as a raw path segment with no `=` at all (a real
# CDN shape, e.g. https://cdn.example/priv/<signed-token>/page1.jpg). Gated on a
# marker segment immediately before the token so an ordinary chapter/page slug,
# which never sits right after a segment literally named "token"/"auth"/"priv",
# is never touched. Catches tokens _segment_holds_secret cannot tell from a
# long lowercase run; _marked_secret still keeps a hyphenated slug of plain words.
SENSITIVE_PATH_SEGMENT = re.compile(
    r"((?:^|/)(?:token|sign(?:ed)?|auth|session|sess|secret|credential|ticket|jwt|access|"
    r"policy|hmac|nonce|cookie|passport|key|priv(?:ate)?|secure)/)"
    # Dots inside the token (a JWT); after it, the next segment, the end, a
    # query, or the punctuation that follows a URL quoted in error text.
    r"([\w.-]{16,})(?=/|$|[?#\s\"'),;])", re.I)


def _marked_secret(path: str) -> bool:
    for m in SENSITIVE_PATH_SEGMENT.finditer(path):
        token = m.group(2)
        parts = [p for p in _SEGMENT_PART.split(token) if p]
        if len(parts) == 1 or any(_random_part(p) for p in parts):
            return True
    return False


# A URL's own credential-shaped parameters (a signed image token, auth_key=,
# access_token=, an S3 signature) and `sid`/`uid` session ids. The pages a
# signed-in browser renders carry these in ordinary links.
# The lookahead finds the keyword once per name. A name pattern with the
# keyword in its middle retries from every keyword, which is quadratic on a
# long run with no "=".
SENSITIVE_QUERY_PARAM = re.compile(
    r"([?&#;])((?:(?=[\w.\-]*?(?:token|sign|auth|session|sess|secret|credential|ticket|jwt|"
    r"access|policy|expires|hmac|nonce|cookie|passport|key))[\w.\-]+|sid|uid|sig|x-amz-[\w.\-]+)"
    r"=)"
    # Through the value's last ASCII character, so only a trailing run of CJK
    # prose survives.
    rf"[^&#\s\"'<>\\]*(?<=[!-~])[^&#\s\"'<>\\{CJK_PUNCTUATION}]*", re.I)

# A query after a relative request path (requests' "url: /book/7?sig=..."),
# which _URL_IN_TEXT (absolute URLs only) doesn't see. A "?" followed by a
# space, as in prose, is not matched.
RELATIVE_QUERY = re.compile(r"(?<=[\w/\]])\?[^\s)'\"<>]+")


def scrub_url_credentials(text):
    """`text` with credential-shaped query values and path segments blanked
    and anything else secret-shaped redacted. Host, path and the parameters
    that name a chapter (read.php?id=5) stay, so a URL scrubbed on two visits
    still compares equal: for a prompt, and for a stored URL the app compares
    rather than shows (strip_url_queries is for one it only shows)."""
    text = SENSITIVE_QUERY_PARAM.sub(r"\1\2[REDACTED]", text or "")
    text = SENSITIVE_PATH_SEGMENT.sub(r"\1[REDACTED]", text)
    return redact_secrets(text)


def display_url(url) -> str:
    """A stored link as the API may show it: http(s) only, scheme + host +
    path, no query, fragment, userinfo or ;params. A pasted link can carry
    a signed token; a path that looks like it holds one is dropped, leaving
    only the host. Anything else (unparsable, scheme-less, file://) gives ""."""
    from urllib.parse import unquote, urlsplit
    try:
        parts = urlsplit(str(url or "").strip())
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not host:
        return ""
    if ":" in host:
        host = f"[{host}]"          # IPv6 keeps its brackets
    path = parts.path.split(";", 1)[0]
    if (_marked_secret(path)
            or any(_segment_holds_secret(s) for seg in path.split("/") for s in (seg, unquote(seg)))):
        path = "/"
    return f"{parts.scheme.lower()}://{host}{port}{path}"


def strip_url_queries(text):
    """Reduces every absolute URL inside `text` to scheme+host+path
    (redact_secrets leaves query strings and fragments alone)."""
    if not text:
        return text
    return _URL_IN_TEXT.sub(lambda m: safe_url(m.group(0)) or "[url]", str(text))


def redact_for_storage(text):
    """redact_secrets plus URL query stripping, for text written to a
    database that ends up in backups."""
    if not text:
        return text
    return strip_url_queries(redact_secrets(str(text)))


from .id_keyed_parse import load_json_reply, parse_id_keyed_json  # noqa: E402,F401  (re-exported: engines and tests import it from here)


class TruncatedReply(str):
    """A reply text the provider cut off at its output limit (Claude
    stop_reason "max_tokens", OpenAI-style finish_reason "length", Gemini
    finishReason MAX_TOKENS). Behaves as the text; the id-keyed loop reads
    the type to ask for the lines still missing in smaller batches."""


# Halvings of a truncated batch's missing lines before the rest stay blank.
_MAX_TRUNCATION_SPLITS = 2
# Most requests one id-keyed batch can make: the original, two halvings (2 + 4)
# and the whole-batch retry, which after a cut-off is at most two chunks.
_MAX_RETRY_CHUNKS = 2
MAX_REQUESTS_PER_BATCH = 1 + 2 + 4 + _MAX_RETRY_CHUNKS


def _echoed_label(reply: str, line_id, speaker) -> bool:
    """The prompt's own "12. " numbering or "[Name] " prefix copied into the line."""
    if re.match(rf"\s*\[?{line_id}\]?\s*[.:)]\s", reply):
        return True
    return bool(speaker) and reply.lstrip().startswith(f"[{speaker}]")


def _parse_unless_shifted(text, batch_ids: list, recover: bool, shown_ids=None) -> dict:
    """parse_id_keyed_json for one request, or {} when the reply's numbering is off by one from
    the ids that request's prompt showed (b, sorted; shown_ids, else the ids asked): it holds
    b[0]-1 (numbered from 0, or a retry of some lines renumbered from 1), or b[-1]+1 without b[0]
    (shifted up). Each of its keys may then sit on the neighbouring line, so every asked line
    counts as missing and is asked again. An extra b[-1]+1 beside b[0] is a made-up number,
    ignored as any unknown key is. Only the asked ids are returned."""
    truncated = isinstance(text, TruncatedReply)
    parsed = parse_id_keyed_json(text, batch_ids, recover=recover, truncated=truncated)
    # A sentence-mode prompt numbers every part of the sentence, not only the asked ones, so an
    # answer for a shown neighbour is in range, not a shift.
    shown = list(shown_ids) if shown_ids else batch_ids
    if not shown or not all(isinstance(i, int) for i in shown):
        return parsed
    first, last = min(shown), max(shown)
    edges = parse_id_keyed_json(text, [first - 1, first, last + 1], recover=recover,
                                truncated=truncated)
    if str(first - 1) in edges or (str(last + 1) in edges and str(first) not in edges):
        return {}
    return parsed


def _id_keyed_batch_request(ids: list, build_batch_text, call_model_fn, max_retries: int = 1,
                            engine_name: str | None = None, recover: bool = False, check_value=None,
                            rejected: dict | None = None, shown_ids=None) -> dict:
    """The actual id-keyed request/parse/retry-missing loop shared by
    request_translations_with_retry below (every engine's own
    translate_batch) and reflect_translate_batch (three passes,
    each with its own prompt shape). build_batch_text(batch_ids) returns
    the prompt-ready text for just those ids -- a retry only re-sends
    whichever ids came back missing, not the whole batch. Returns
    {str(id): value} for whichever ids actually came back with a usable
    value; a still-missing id after max_retries just isn't a key here,
    same contract parse_id_keyed_json already documents.

    engine_name: opts into the best-effort soft-refusal text
    heuristic (see _detect_soft_refusal_text) -- deliberately not passed
    by reflect_translate_batch's own three calls, since refusal detection is scoped
    to the plain translate_batch path each engine's own translate_batch
    already raises ContentModerationBlocked from directly for a real
    structural signal; left None there keeps Reflect mode's behavior
    exactly as it was.

    recover and check_value are for local models: recover is passed to
    parse_id_keyed_json, call_model_fn then also gets the ids being asked
    for, and check_value(id_str, text) returns why a value can't be written
    (None if it can). A rejected value counts as missing, so it is asked for
    again; rejected (a dict) ends up holding {id_str: reason} for those still
    rejected at the end. shown_ids(batch_ids) returns the ids build_batch_text numbers in
    its prompt when that is more than the ids asked."""
    result_map = {}
    store = _answered_var.get()
    if store is not None and engine_name:
        # Keyed by engine name: a different provider's retry starts fresh, but two models of one
        # engine in a fallback chain share their answers.
        result_map = store.setdefault(engine_name, {})
    retries_left = max_retries
    # (ids to ask for, halvings so far); a cut-off reply's missing ids go back
    # as two smaller batches instead of the same oversized one.
    queue = [(list(ids), 0)]
    leftover = []  # ids that came back missing without a cut-off, for the one whole retry
    smallest_truncated = None
    while queue:
        next_queue = []
        for asked_ids, depth in queue:
            batch_ids = [i for i in asked_ids if str(i) not in result_map]
            if not batch_ids:
                continue
            # Cancel, or a batch deadline, must stop every queued request.
            cancelled = _cancel_check_var.get()
            if cancelled is not None and cancelled():
                raise TranslationCancelled("cancelled")
            batch_text = build_batch_text(batch_ids)
            text = (call_model_fn(batch_text, batch_ids) if recover
                    else call_model_fn(batch_text))
            # By id, never position: a short, padded or reordered reply would
            # otherwise shift translations onto the wrong lines.
            parsed = _parse_unless_shifted(text, batch_ids, recover,
                                           shown_ids(batch_ids) if shown_ids else None)
            if check_value is not None:
                for key in list(parsed):
                    reason = check_value(key, parsed[key])
                    if reason:
                        value = parsed.pop(key)
                        if rejected is not None:
                            rejected[key] = RejectedReason(reason, value)
                    elif rejected is not None:
                        rejected.pop(key, None)
            if engine_name and text.strip() and not parsed:
                # A real structural refusal signal (stop_reason/refusal) is
                # already checked -- and raises directly -- inside each
                # engine's own translate_batch, before the text ever reaches
                # here. Reaching here with non-empty text that parsed to
                # nothing means no such signal was available, so this is the
                # lower-confidence, best-effort fallback.
                soft_reason = _detect_soft_refusal_text(text)
                if soft_reason:
                    raise ContentModerationBlocked(engine_name, soft_reason)
            result_map.update(parsed)
            missing = [i for i in batch_ids if str(i) not in result_map]
            if not missing:
                continue
            if isinstance(text, TruncatedReply):
                smallest_truncated = min(smallest_truncated or len(batch_ids), len(batch_ids))
                if len(missing) > 1 and depth < _MAX_TRUNCATION_SPLITS:
                    half = (len(missing) + 1) // 2
                    next_queue += [(missing[:half], depth + 1), (missing[half:], depth + 1)]
                elif len(missing) < len(batch_ids):
                    leftover += missing  # smaller than the batch that was cut off
                # Otherwise nothing was gained at this size, and asking again
                # would bill the same cut-off: the lines stay blank.
            else:
                leftover += missing
        queue = next_queue
        if not queue and leftover and retries_left > 0:
            retries_left -= 1
            # Once any batch was cut off, a retry is smaller than that batch.
            size = max(1, smallest_truncated - 1) if smallest_truncated else len(leftover)
            chunks = [leftover[i:i + size] for i in range(0, len(leftover), size)]
            queue = [(chunk, _MAX_TRUNCATION_SPLITS) for chunk in chunks[:_MAX_RETRY_CHUNKS]]
            leftover = []
    return result_map


# Ollama's JSON schema lets a string end only at a plain double quote, so a model
# that opens a quoted title ("about "L's World"") has its line closed right there:
# "I'm curious about ", "Oh, ". The cut leaves a Latin letter, digit or comma and
# then ASCII spaces; anything else (CJK targets, a dash, an emoji) is left alone.
_CUT_AT_QUOTE = re.compile(r"[A-Za-z0-9,]\x20+\Z")


def request_translations_with_retry(zh_lines: list, speaker_names, call_model_fn, max_retries: int = 1,
                                     engine_name: str | None = None, line_languages=None,
                                     sentence_groups=None, recover_replies: bool = False,
                                     check_replies: bool = False, allowed_runs=(),
                                     rejected: dict | None = None):
    """
    The shared id-keyed request/parse/retry-missing logic behind every
    LLM translation engine's own translate_batch (Claude/DeepSeek/
    Gemini/Ollama) -- built once here instead of once per engine, same
    reasoning as call_llm_json's own consolidation elsewhere in this file.

    call_model_fn(numbered_text: str) -> raw response text from the
    model; each engine supplies its own closure that does its own API
    call (and updates its own usage tracking) with the given numbered
    lines substituted into its own instructions.

    This is what actually fixes the real bug this replaces: the old
    code trusted a plain JSON array's POSITION to mean the same thing as
    the input batch's position, so a response one line short (a common
    LLM failure: merging two lines into one, or silently dropping a
    line) silently shifted every translation after the gap onto the
    wrong line. Requesting an id-keyed object and looking up by id
    instead of position means a missing/extra/reordered response entry
    can only ever affect ITS OWN line, never any other one -- and this
    retries the specific lines that came back missing (once) before
    giving up and leaving only THOSE blank, rather than treating one
    incomplete response as a reason to redo (or lose) the whole batch.

    sentence_groups: optional lists of positions in zh_lines that are one
    sentence cut into timed fragments (sentence_groups.group_fragments).
    Each is shown as the whole sentence plus its numbered parts; the reply
    is still one translation per fragment id. Omitted, the request is
    exactly the plain numbered list.

    recover_replies (local models): call_model_fn(numbered_text, ids) also
    gets the ids asked for, and a draft or cut-off reply is recovered (see
    _recover_id_keyed). check_replies: each value is checked before it is
    used: the prompt's own numbering or speaker prefix, JSON, source script
    outside allowed_runs, reasoning or an absurd length makes it missing.
    A refusal opener is not checked per line ("I won't leave you." is
    dialogue); the whole-reply check above still applies. rejected (a dict)
    gets {position in zh_lines: reason} for lines left untranslated that way.
    """
    # Keys are 1..n for this one call, not the lines' database ids: a model
    # copying ninety near-identical six-digit ids slips a digit or skips one,
    # and an unknown key is thrown away. The map is built once per call, so
    # a retry inside it asks the same numbers for the same lines.
    ids = list(range(1, len(zh_lines) + 1))
    pos = {i: p for p, i in enumerate(ids)}

    groups_by_id = {}
    for group in sentence_groups or []:
        group_ids = [ids[p] for p in group]
        groups_by_id.update({i: group_ids for i in group_ids})

    def grouped_shown_ids(batch_ids):
        # A retry re-sends the whole sentence of any missing fragment, so the
        # model sees the sentence it is distributing; ids already answered
        # are ignored when the reply is parsed.
        wanted = set(batch_ids)
        for i in batch_ids:
            wanted.update(groups_by_id.get(i, ()))
        return [i for i in ids if i in wanted]

    def build_grouped_batch_text(batch_ids):
        shown = grouped_shown_ids(batch_ids)
        line_text = {i: build_numbered_lines(
            [i], [zh_lines[pos[i]]], [speaker_names[pos[i]]] if speaker_names else None,
            [line_languages[pos[i]]] if line_languages and len(line_languages) == len(zh_lines)
            else None) for i in shown}
        return render_grouped(shown, line_text, groups_by_id, {i: zh_lines[pos[i]] for i in shown})

    def build_batch_text(batch_ids):
        if groups_by_id:
            return build_grouped_batch_text(batch_ids)
        batch_lines = [zh_lines[pos[i]] for i in batch_ids]
        batch_names = ([speaker_names[pos[i]] for i in batch_ids] if speaker_names else None)
        batch_langs = ([line_languages[pos[i]] for i in batch_ids]
                       if line_languages and len(line_languages) == len(zh_lines) else None)
        return build_numbered_lines(batch_ids, batch_lines, batch_names, batch_langs)

    def check_value(key, value):
        p = pos[int(key)]
        if _echoed_label(value, key, speaker_names[p] if speaker_names else None):
            return "copied the prompt's numbering or speaker"
        if _CUT_AT_QUOTE.search(value):
            return "cut off where a quote mark began"
        return unusable_reply(zh_lines[p], value, allowed_runs)

    still_rejected = {}
    result_map = _id_keyed_batch_request(ids, build_batch_text, call_model_fn, max_retries,
                                         engine_name=engine_name, recover=recover_replies,
                                         check_value=check_value if check_replies else None,
                                         rejected=still_rejected,
                                         shown_ids=grouped_shown_ids if groups_by_id else None)
    if rejected is not None:
        rejected.update({pos[int(k)]: reason for k, reason in still_rejected.items()})
    # Back to input order by id; a still-missing id is "" (untranslated),
    # never filled from a neighbour's slot.
    return [result_map.get(str(i), "") for i in ids]


def request_checked_translations(engine, zh_lines: list, context: dict, call_model_fn) -> list:
    """request_translations_with_retry for an engine that may run a small model: a draft or
    cut-off reply is recovered and every value is checked. engine.last_rejected keeps {line id:
    reason} for the lines left untranslated because every reply for them was unusable."""
    rejected = {}
    line_ids = context.get("line_ids") or []
    try:
        return request_translations_with_retry(
            zh_lines, context.get("speaker_labels"), call_model_fn,
            engine_name=engine.name,
            line_languages=context.get("line_languages"),
            sentence_groups=context.get("sentence_groups"), recover_replies=True,
            # The reply guard set to Off in Settings switches these off too. Its
            # checks read the reply as English (CJK in it is source left behind),
            # so a request into Chinese, Japanese or Korean skips them.
            check_replies=(context.get("check_replies") is not False
                           and context.get("target_language", "en") == "en"),
            allowed_runs=allowed_source_runs(context.get("glossary_terms"),
                                             context.get("style_guidelines") or ""),
            rejected=rejected)
    finally:
        # Merged, not replaced: an extra call for some of a batch's lines
        # (sentence mode, the reply guard) must not unflag the others.
        for line_id in line_ids:
            engine.last_rejected.pop(line_id, None)
        engine.last_rejected.update({line_ids[p]: reason for p, reason in rejected.items()
                                     if p < len(line_ids) and isinstance(line_ids[p], int)})


# ---------------------------------------------------------------------------
# Content-moderation refusal detection
# ---------------------------------------------------------------------------

class ContentModerationBlocked(Exception):
    """Raised by an engine's own translate_batch when the provider's own
    safety/content-moderation system blocked the request -- distinct from
    any other failure (a network error, a malformed response) so the
    caller can flag the affected line(s) accurately instead of showing a
    raw/cryptic error or silently leaving them blank. engine: the
    provider's short name (e.g. "gemini"). reason: whatever real reason
    string the provider itself gave (a blockReason/finishReason/refusal
    field) -- never a guess."""

    def __init__(self, engine: str, reason: str):
        self.engine = engine
        self.reason = reason
        super().__init__(f"{engine} blocked this request: {reason}")


def usable_reply(engine_name: str, text: str, why, default, strict: bool):
    """text, or `default` for an empty or withheld reply. A strict (bounded)
    caller gets an error instead, `why` itself when it is the provider's own
    block; the others have always parsed such a reply into their own
    default, so it is logged with its reason."""
    if text:
        return text
    if strict:
        if isinstance(why, Exception):
            raise why
        raise RuntimeError("The AI engine returned an empty reply (it may have run out of output tokens).")
    import applog
    applog.get_logger().warning("%s sent no usable reply (%s)", engine_name,
                                redact_secrets(str(why))[:200])
    return default


# Best-effort, lower-confidence fallback for the "soft refusal" case
# Only reached when a batch's raw response text is
# non-empty but zero ids parsed out of it, AND no real structural signal
# (stop_reason/refusal -- checked inside each engine's own translate_batch,
# which raises ContentModerationBlocked directly when one exists) was
# available. A short, deliberately narrow list of clear refusal-shaped
# openers -- this can both false-positive (a legitimate translation that
# happens to start this way) and false-negative (a refusal phrased some
# other way), so it's a secondary signal, not the primary detection path.
_SOFT_REFUSAL_OPENERS = (
    "i can't", "i cannot", "i won't", "i will not",
    "i'm not able to", "i am not able to", "i'm unable to", "i am unable to",
    "sorry, i can't", "sorry, i cannot",
    "i'm sorry, but i can't", "i'm sorry, but i cannot",
    "i apologize, but i can't", "i apologize, but i cannot",
)


def _detect_soft_refusal_text(text: str):
    """None, or the matched opener's own surrounding text (truncated) as
    the best-effort "reason" -- see _SOFT_REFUSAL_OPENERS above."""
    stripped = text.strip()
    lowered = stripped.lower()
    for opener in _SOFT_REFUSAL_OPENERS:
        if lowered.startswith(opener):
            return stripped[:200]
    return None


# Openers that apologise first. "I can't"/"I won't" alone open real dialogue
# ("I won't leave you."), so only these count when one reply is one line.
_APOLOGY_REFUSAL_OPENERS = tuple(o for o in _SOFT_REFUSAL_OPENERS
                                 if o.startswith(("sorry", "i'm sorry", "i apologize")))


def is_apology_refusal(text: str) -> bool:
    return text.strip().lower().startswith(_APOLOGY_REFUSAL_OPENERS)


# Per-request timeout (seconds) for the Anthropic/OpenAI SDK clients, so a
# hung server can't leave a job stuck at "running". A non-streaming reply
# sends nothing until it is complete, and a 4000-token batch from a slow
# model can pass the cloud REST paths' 120 s, so this uses the slow-path
# bound the Ollama REST call uses (300 s) rather than retrying (and
# re-billing) a reply that was still coming.
SDK_REQUEST_TIMEOUT = 300


def _sdk_http_timeout(sdk):
    # The SDK's own Timeout class: newer releases ship their own httpx and
    # reject a Timeout from the httpx package. read is a per-read idle bound
    # (a non-streamed reply sends nothing until it is done); the short
    # connect/pool bounds stop a dead host or an exhausted pool eating it.
    return sdk.Timeout(connect=10.0, read=SDK_REQUEST_TIMEOUT, write=30.0, pool=10.0)


# max_retries=0: call_with_backoff and FallbackEngine are the retry layers the
# user can cancel and see; the SDK's own two hidden retries would triple every
# wait and keep re-billing in a thread nobody can stop.
def make_anthropic_client(api_key: str):
    import anthropic
    return anthropic.Anthropic(api_key=api_key, timeout=_sdk_http_timeout(anthropic), max_retries=0)


def make_openai_client(api_key: str, base_url: str | None = None):
    import openai
    return openai.OpenAI(api_key=api_key, base_url=base_url, timeout=_sdk_http_timeout(openai),
                         max_retries=0)
