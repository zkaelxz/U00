"""
services/metadata_service.py -- Media analysis and metadata auto-fill for one
drama, the API counterpart of the New-drama form's
"Analyze a media file" and "Auto-fill from a public listing page" expanders.

  - analyze_media: ffprobe read of the drama's stored media. Numbers and
    booleans only -- no path, filename or track title is returned.
  - autofill_suggestion: fetches a public page (or takes pasted text), asks
    the chosen LLM engine for bibliographic fields and RETURNS them; nothing
    is written.
  - apply_autofill: writes only the whitelisted fields, through
    drama_service.update_drama_metadata (which re-validates them).
  - romanize_credits: asks the LLM for readable forms of the credits and
    writes only the four *_romanized fields (the originals are untouched).

Safety: a client-supplied URL must be http(s) with a public host -- every
address the host resolves to (and every redirect hop, followed manually) must
be global (not loopback/private/link-local/reserved). The connection is then
pinned to the validated IP (Host header, TLS SNI and certificate verification
keep the original hostname), so a second DNS answer cannot redirect it. All
fetches carry
timeout=, keys are resolved server-side and never sent by clients, and
exception text is never echoed (fixed messages only), so no secret can reach
an error.

No FastAPI import: plain dicts in, plain dicts out.
"""
import math
import os
import socket  # noqa: F401  (tests patch metadata_service.socket.getaddrinfo)
from typing import Optional

from lib import ids as lib_ids
import db
import media_inspect
import metadata_lookup
from engine_backends import engine_registry
from engine_backends import paid_calls
from services import drama_service, engine_failure_service, settings_service, translate_service
from lib import http, url_guard
from lib.errors import (
    DependencyUnavailableError,
    InvalidInputError,
    MissingKeyError,
    NotFoundError,
)

SUGGEST_FIELDS = ("title_en", "title_zh", "author", "studio", "director", "voice_actors",
                  "summary")
APPLY_FIELDS = SUGGEST_FIELDS + ("source_url",)
MAX_PAGE_TEXT_CHARS = 200_000
MAX_FETCH_BYTES = 2_000_000
MAX_REDIRECTS = 3
FETCH_TIMEOUT = 20
# Wall-clock limit for reading a page body; the per-read timeout alone
# restarts on every byte a slow server drips.
FETCH_DEADLINE = 30
# Metadata lookups default to Gemini, whose free tier covers them; an
# omitted engine must not quietly spend on a paid one.
DEFAULT_ENGINE = "gemini"

_FETCH_FAILED = "The page could not be fetched. Paste the page text instead."
_BAD_URL = "url must be a valid http:// or https:// address."


def require_drama(drama_id) -> dict:
    drama = None
    if lib_ids.is_id(drama_id):
        drama = db.get_drama(drama_id)
    if drama is None:
        raise NotFoundError("No title with that id.")
    return drama


def stored_media_path(drama_id, drama) -> Optional[str]:
    """Video first, else audio; a bare filename inside the drama folder that
    is a regular file whose real path stays inside it."""
    base = os.path.realpath(os.path.join(db.DRAMAS_DIR, str(drama_id)))
    for col in ("source_video_filename", "audio_filename"):
        name = drama.get(col)
        if not name or name != os.path.basename(name):
            continue
        path = os.path.realpath(os.path.join(base, name))
        if os.path.dirname(path) == base and os.path.isfile(path):
            return path
    return None


_PROBE_FAILED = {
    "missing": "Media analysis is unavailable: ffprobe is not installed or not on PATH.",
    "timeout": "Media analysis is unavailable: ffprobe took too long reading this file.",
    "unreadable": "Media analysis is unavailable: ffprobe cannot read this file.",
}


def list_platforms() -> dict:
    """The curated directory of official platforms (sources/known_sites.py); nothing is fetched."""
    from sources import known_sites
    return {"platforms": [dict(s) for s in known_sites.KNOWN_SITES]}


def analyze_media(drama_id: int) -> dict:
    """NotFoundError unknown drama; InvalidInputError no stored media;
    DependencyUnavailableError if ffprobe is missing or cannot read it."""
    drama = require_drama(drama_id)
    path = stored_media_path(drama_id, drama)
    if path is None:
        raise InvalidInputError("This title has no media file yet.")
    try:
        probe = media_inspect.run_ffprobe(path)
    except media_inspect.ProbeError as e:
        reason = getattr(e, "reason", None)
        raise DependencyUnavailableError(_PROBE_FAILED.get(
            reason if isinstance(reason, str) else "", _PROBE_FAILED["unreadable"])) from e
    fmt = probe.get("format") or {}
    try:
        duration = float(fmt.get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    has_video = False
    audio = []
    for s in probe.get("streams") or []:
        kind = s.get("codec_type")
        if kind == "video" and not (s.get("disposition") or {}).get("attached_pic"):
            has_video = True
        elif kind == "audio":
            audio.append(s)
    sample_rate = None
    if audio:
        try:
            sample_rate = int(audio[0].get("sample_rate"))
        except (TypeError, ValueError):
            sample_rate = None
    # Parity P05: resolution, subtitle tracks and the suggested (never
    # applied) pipeline.
    try:
        info = media_inspect.analysis_from_probe(probe, os.path.basename(path))
    except (TypeError, ValueError, AttributeError):
        info = None
    return {"drama_id": drama_id, "duration_seconds": duration, "has_video": has_video,
            "has_audio": bool(audio), "audio_track_count": len(audio),
            "sample_rate": sample_rate,
            "width": _positive_int(info.width) if info else None,
            "height": _positive_int(info.height) if info else None,
            "fps": info.fps if info and isinstance(info.fps, (int, float))
            and math.isfinite(info.fps) and info.fps > 0 else None,
            "subtitle_tracks": [
                {"index": t.index if isinstance(t.index, int) else None,
                 "codec": str(t.codec)[:40],
                 "language": str(t.language)[:40] if t.language else None,
                 "importable": isinstance(t.index, int) and media_inspect.is_text_subtitle(str(t.codec)),
                 "picture": isinstance(t.index, int) and media_inspect.is_picture_subtitle(str(t.codec))}
                for t in info.subtitle_tracks] if info else [],
            "suggested_pipeline": list(info.suggested_pipeline) if info else [],
            "content_type_guess": str(info.content_type_guess)[:40] if info else None,
            "content_type_reason": str(info.content_type_reason)[:200] if info else None}


def _positive_int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def check_public_url(url: str) -> str:
    """http(s) only, with a host whose every resolved address is public
    (the rule itself lives in lib.url_guard, shared with sources/http).

    Returns the first validated address, which the caller must connect to.
    """
    if not isinstance(url, str) or len(url) > drama_service.MAX_URL_LEN:
        raise InvalidInputError(_BAD_URL)
    try:
        return url_guard.resolve_public(url)
    except url_guard.URLResolveError:
        raise DependencyUnavailableError(_FETCH_FAILED) from None
    except url_guard.UnsafeURLError as e:
        if str(e) == url_guard.NOT_PUBLIC:
            raise InvalidInputError("url must point to a public web address.") from None
        raise InvalidInputError(_BAD_URL) from None


def _fetch_page_text(url: str) -> str:
    try:
        from bs4 import BeautifulSoup
    except ImportError as e:
        raise DependencyUnavailableError("Fetching pages needs requests and beautifulsoup4 "
                                         "installed.") from e
    try:
        resp = http.get(url, timeout=FETCH_TIMEOUT, max_bytes=MAX_FETCH_BYTES, truncate=True,
                        deadline=FETCH_DEADLINE, guard=check_public_url,
                        max_redirects=MAX_REDIRECTS,
                        headers={"User-Agent": "Mozilla/5.0 (compatible; BaiheStudio/1.0)"})
        if not resp.ok:
            raise http.FetchError()
    except http.FetchError:
        raise DependencyUnavailableError(_FETCH_FAILED) from None
    soup = BeautifulSoup(resp.text(),
                         "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return "\n".join(ln.strip() for ln in soup.get_text("\n").splitlines()
                     if ln.strip())[:MAX_PAGE_TEXT_CHARS]


def _api_key(engine_name: str) -> Optional[str]:
    if engine_name == "ollama":
        return "local"
    return translate_service.resolve_api_key(engine_name)


def autofill_suggestion(drama_id: int, url: Optional[str] = None,
                        page_text: Optional[str] = None,
                        engine_name: Optional[str] = None) -> dict:
    """Returns {"drama_id", "suggestion": {whitelisted fields found},
    "found": bool}; writes nothing. Exactly one of `url` / `page_text`.
    Unknown drama 404; bad input 422; no key / fetch failure / LLM failure
    503 (fixed text)."""
    require_drama(drama_id)
    if bool(url) == bool(page_text and page_text.strip()):
        raise InvalidInputError("Pass exactly one of url or page_text.")
    engine_name = engine_name or DEFAULT_ENGINE
    supported = [e for e, cls in engine_registry.ENGINES.items()
                 if getattr(cls, "supports_reference", False)]
    if engine_name not in supported:
        raise InvalidInputError("That engine cannot extract metadata.",
                                details={"allowed": supported})
    if url:
        check_public_url(url)
    api_key = _api_key(engine_name)
    if not api_key:
        raise MissingKeyError(engine_name)
    text = _fetch_page_text(url) if url else (page_text or "")[:MAX_PAGE_TEXT_CHARS]
    if not text.strip():
        return {"drama_id": drama_id, "suggestion": {}, "found": False}
    try:
        engine = engine_registry.get_engine(
            engine_name, api_key, free_tier=bool(settings_service.get("gemini_free_tier")),
            base_url=settings_service.ollama_url()
            if engine_name == "ollama" else None)
        with paid_calls.logged_calls(engine, "metadata_autofill", drama_id=drama_id):
            found = metadata_lookup.extract_metadata_llm(text, engine)
    except Exception as e:
        raise engine_failure_service.engine_failure(
            e, engine_name, "The metadata lookup service is unavailable.") from None
    suggestion = {k: v.strip() for k, v in (found or {}).items()
                  if k in SUGGEST_FIELDS and isinstance(v, str) and v.strip()}
    if suggestion and url:
        suggestion["source_url"] = url
    return {"drama_id": drama_id, "suggestion": suggestion, "found": bool(suggestion)}


CREDIT_FIELDS = ("author", "studio", "director", "voice_actors")


def romanize_engine_name(drama_id: int, engine_name: Optional[str] = None) -> str:
    """The engine a romanize call will use: the one asked for, else the
    drama's translation engine, else the default (so the route can check
    engines.paid against the engine that really runs)."""
    drama = require_drama(drama_id)
    return engine_name or drama.get("translation_engine") or DEFAULT_ENGINE


def romanize_credits(drama_id: int, engine_name: Optional[str] = None) -> dict:
    """The Workspace "Romanize credits" button (inventory P13): asks an LLM
    for readable English forms of the author, studio, director and cast and
    stores them in the *_romanized fields beside the untouched originals.
    Returns {"drama_id", "romanized": {field: value}, "updated": bool};
    `updated` is False when the engine gave nothing usable (nothing is
    written then). No credits 422; no key / engine failure 503 (fixed text)."""
    from translate import translation_guide
    drama = require_drama(drama_id)
    engine_name = engine_name or drama.get("translation_engine") or DEFAULT_ENGINE
    supported = [e for e, cls in engine_registry.ENGINES.items()
                 if getattr(cls, "supports_reference", False)]
    if engine_name not in supported:
        raise InvalidInputError("That engine cannot romanize credits; use an LLM engine.",
                                details={"allowed": supported})
    credits = {k: (drama.get(k) or "").strip() for k in CREDIT_FIELDS}
    if not any(credits.values()):
        raise InvalidInputError("Add an author, studio, director or cast first.")
    api_key = _api_key(engine_name)
    if not api_key:
        raise MissingKeyError(engine_name)
    from services import translate_run_service   # lazy: heavy import
    translate_run_service.refuse_when_cap_spent(
        engine_name, bool(settings_service.get("gemini_free_tier")), None)
    try:
        engine = engine_registry.get_engine(
            engine_name, api_key, free_tier=bool(settings_service.get("gemini_free_tier")),
            base_url=settings_service.ollama_url()
            if engine_name == "ollama" else None)

        log = paid_calls.usage_logger(drama_id, engine_name, engine, "romanize_credits")
        found = translation_guide.romanize_metadata(
            credits, engine, source_language=drama.get("source_language") or "zh",
            usage_cb=log)
    except Exception as e:
        raise engine_failure_service.engine_failure(
            e, engine_name, "The romanization service is unavailable.") from None
    romanized = {k: v.strip()[:drama_service.MAX_NAME_LEN] for k, v in (found or {}).items()
                 if k in CREDIT_FIELDS and credits.get(k) and isinstance(v, str) and v.strip()}
    if romanized:
        # All four: a credit not returned (e.g.
        # one since removed) loses its stale romanized form.
        db.update_drama(drama_id, **{f"{k}_romanized": romanized.get(k) for k in CREDIT_FIELDS})
    return {"drama_id": drama_id, "romanized": romanized, "updated": bool(romanized)}


def apply_autofill(drama_id: int, fields: dict) -> dict:
    """Writes only APPLY_FIELDS through update_drama_metadata; returns the
    drama detail. Unknown keys or an empty set are InvalidInputError."""
    require_drama(drama_id)
    if any(k not in APPLY_FIELDS for k in fields):
        raise InvalidInputError("Only autofill suggestion fields can be applied.",
                                details={"allowed": list(APPLY_FIELDS)})
    chosen = {k: v for k, v in fields.items() if v is not None}
    if not chosen:
        raise InvalidInputError("No fields to apply.")
    return drama_service.update_drama_metadata(drama_id, **chosen)
