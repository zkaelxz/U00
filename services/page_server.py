"""
services/page_server.py -- the small, localhost-only HTTP endpoint the browser
extension talks to.

**Why this exists at all.** The adapters in `sources/` do bulk import:
they fetch a chapter, track new ones, and build an offline library. This
is the other half -- "translate the page I am looking at right now" --
and it reaches content the adapters structurally can't, *without this app
ever touching a protection mechanism*. On a site whose pages are
tile-scrambled, delivered as `blob:` objects that only exist
inside the rendering tab, or gated behind a signed-in session
(Bilibili Manga), the person's own browser has **already** done the
decrypting, descrambling and authenticating, because they are reading the
page legitimately. An extension reads what is on their screen. No
headless driving, no pacing games, no session to forge. It is strictly
less invasive than what this app already does, and it also covers the
sites with no adapter at all, which is most of them.

**What this module is not.** It is not a second translation pipeline.
Everything here funnels into the existing, tested `scanlate/scanlate.py` chain
(`detect_and_ocr_page` -> `translate_page_bubbles`) and the existing
`sources.pipeline.add_page_images` import path, which is the same one
Scanlate's own manual upload uses. This module is an *input surface*, and
the deliberate whole of its own logic is: authenticate the caller, bound
what it may send, put the bytes somewhere `scanlate` can read, and hand
back boxes in image coordinates.

Deliberately stdlib-only (`http.server`): no new dependency, so there is
nothing to register in `diagnostics.py`'s `OPTIONAL_DEPENDENCIES`. The
planning session's own note that a browser extension "only needs *some*
small local HTTP endpoint, not necessarily the full FastAPI+React
migration" is correct, and this is that endpoint -- the deferred M8+
migration is not a prerequisite.

## Security, and why each rule is here

- **Bound to `127.0.0.1` only, never `0.0.0.0`.** A local port that
  accepts images and runs OCR must not be reachable from the network.
  The peer address is checked a second time per request, so a future
  change to the bind address can't silently open it up.
- **A token is required on every request, in a header, never in a URL.**
  Any page in any tab can make requests to localhost, so an
  unauthenticated endpoint would let any site quietly drive this app.
  The token follows this repo's existing secret rule
  (`engine_shared.redact_secrets`): header only, and never written
  to a URL, a log line, or a stored error. Compared with
  `secrets.compare_digest`.
- **A custom header is itself the cross-site defence.** A web page
  cannot set one on a cross-origin request without a successful CORS
  preflight, so this server answers no preflight and sends no
  `Access-Control-Allow-Origin` at all. That is why the extension does
  its fetch from its *service worker* (which has `host_permissions` and
  so is not subject to page CORS) rather than from the content script.
  Do not "fix" a CORS error here by adding a permissive header -- that
  would hand every website in the browser an open endpoint.
- **Bounded input.** Body size, per-image size and image count are all
  capped, and only real image content types are accepted, so a stray or
  hostile request can't pin the OCR backend or exhaust memory.
- **Timeouts.** Every connection gets one, per this project's standing
  rule that a hung peer must never leave work stuck forever.

## Threading

`scanlate`'s model caches (`_bubble_ml_model`, `image_ocr/ocr.py`'s
`_paddle_instances`, ...) are plain module globals with no locking, so
two concurrent requests could race on first load. Every pipeline run
therefore happens under `_PIPELINE_LOCK`: requests queue instead of
racing. Only detection and OCR (and storing their result) are serialised;
translation runs outside the lock so an LLM call never stalls other pages
or a Cancel. This is a single-user local app, so serialising is the right
trade rather than a bug.
An overlay page's redraw takes turns on `TYPESET_LOCK` instead, since it
uses only the eraser, which locks itself (`scanlate_lama`).

A stored page is visible to other requests before it is translated; see
`page_turns` for how captures of one page or one title take turns.

## Where the translation settings come from

The server runs on its own background thread with no request session of
the API's to read settings from. `services/extension_service.py` registers
a config provider (`set_config_provider`) that resolves the saved engine
and its key from `.env` server-side on every request, so a key saved in
Settings applies to the next page without a restart; API keys are never
stored in the database.
With no engine configured the endpoint still detects and OCRs, and says
so in its `notes` -- it never silently returns untranslated text as
though it had translated it.
"""

import contextlib
import json
import os
import secrets
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from comic import page_capture_checks
import storage
from lib.link_new import link_new
from comic import page_turns

# Deliberately not adjacent to the API's port (8600), so a person reading a
# port number in a browser URL bar can tell which of the two they are looking at.
DEFAULT_PORT = 8756
TOKEN_HEADER = "X-Baihe-Token"
TOKEN_FILENAME = "extension_token.txt"

MAX_BODY_BYTES = 64 * 1024 * 1024      # whole request, base64 included
MAX_IMAGE_BYTES = 12 * 1024 * 1024     # one decoded image
MAX_IMAGES_PER_REQUEST = 12            # a spread or one visible strip
MAX_TEXT_CHARS = 20000                 # a generous chapter's worth of prose
REQUEST_TIMEOUT_SECONDS = 120.0

# standalone_translate only ever translates one side of a pair
# with English -- see its own docstring -- so /text is bound to the same
# assumption rather than accepting an arbitrary language pair it can't
# actually serve.
ALLOWED_TEXT_LANGUAGES = {"zh", "ja", "ko", "en"}

PIPELINE_LOCK = page_turns.FairLock()
# Overlay redraws (erase + letter) take turns on this lock rather than PIPELINE_LOCK, so the next
# page is read while the last one is redrawn. The eraser is the one model the redraw loads, and
# scanlate_lama locks its own load and run.
TYPESET_LOCK = page_turns.FairLock()

_server_lock = threading.Lock()
_server_started = False
_server = None          # the running ThreadingHTTPServer, for stop_server()
# The API's own port, which /health hands the extension for its "open the app"
# link. The API pushes it in at startup because services may not import api/.
_app_port = None
# Bumped by every start and stop, so a server thread still binding when
# stop_server() runs knows not to serve, and a failed old start can't mark a
# newer one as stopped.
_server_generation = 0

_config_lock = threading.Lock()
_config = {
    "engine": None,            # engine name, e.g. "claude"; None = OCR only
    "model": None,             # model key for that engine; None = its default
    "api_key": "",
    "free_tier": False,
    "base_url": None,
    "hf_token": None,
    "tesseract_cmd": None,
    "ocr_backend": None,       # None = auto, by source language
    "detect_backend": "auto",
}


class EndpointError(Exception):
    """A request this endpoint refuses, with the HTTP status to answer.

    Carries only text this module wrote itself -- never an echo of a
    header value, so a token can't be reflected back into a response.
    """

    def __init__(self, status: int, message: str, code: str = ""):
        super().__init__(message)
        self.status = status
        self.message = message
        # A fixed word a client can act on where the status alone is ambiguous; older
        # clients read only `error`, so it rides beside it.
        self.code = code

    def answer(self) -> dict:
        return {"error": self.message, **({"code": self.code} if self.code else {})}


# -- the token ---------------------------------------------------------
def token_path() -> str:
    """`db.LIBRARY_DIR` is re-read on every call, never captured at
    import time, because `db.configure_library_dir()` rebinds it (tests
    rely on that, and so does portable mode)."""
    import db
    return os.path.join(db.LIBRARY_DIR, TOKEN_FILENAME)


_TOKEN_SETTLE_SECONDS = 0.2


def load_or_create_token() -> str:
    """The endpoint's own shared secret, generated once into the library
    folder. Not an API key and not stored in the database: it only ever
    proves "the thing calling me is the extension this person pasted the
    token into"."""
    path = token_path()
    existing = _read_token(path)
    if existing:
        return existing
    token = secrets.token_urlsafe(32)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # Settings and the extension's first calls can all ask at once: written
    # whole under a temp name (mkstemp's file is already owner-only) and
    # given its name only if no other request's token got there first, so
    # nobody reads a half-written token or is handed one that is replaced.
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".extension_token_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token)
        try:
            link_new(tmp, path)
        except FileExistsError:
            existing = _read_token(path)
            if not existing:
                # Without hard links link_new puts an empty placeholder in
                # place before the token: give that writer a moment rather
                # than replace a token it has already handed out.
                time.sleep(_TOKEN_SETTLE_SECONDS)
                existing = _read_token(path)
            if existing:
                return existing
            os.replace(tmp, path)   # an empty file an older version left on a crash
    finally:
        with contextlib.suppress(OSError):
            os.remove(tmp)
    return token


def _read_token(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _token_matches(sent: str, expected: str) -> bool:
    """Constant-time compare. A non-ASCII header value can't be a token
    this module generated, so it's rejected without trying to encode it
    into a comparison."""
    if not sent or not expected:
        return False
    try:
        return secrets.compare_digest(sent.encode("ascii"), expected.encode("ascii"))
    except UnicodeEncodeError:
        return False


# -- configuration pushed in from the UI -------------------------------
# Optional callable returning config overrides, read on every request. The
# API registers one (services/extension_service.py) that resolves the saved
# engine and its key from .env server-side, so a key saved in Settings after
# startup is picked up on the next page without another push.
_config_provider = None


def set_translation_config(**kwargs):
    """Sets the base config the provider's values are merged over; called
    by services/extension_service.push_translation_config (when the server
    starts and when the extension's engine setting changes).
    Unknown keys are ignored rather than raising, so adding a config field
    can't break a running server."""
    with _config_lock:
        for key, value in kwargs.items():
            if key in _config:
                _config[key] = value


def set_app_port(port):
    global _app_port
    _app_port = port


def set_config_provider(provider):
    """Registers (or, with None, removes) the per-request config provider.
    Its dict is merged over the pushed config; unknown keys are ignored."""
    global _config_provider
    with _config_lock:
        _config_provider = provider


def get_translation_config() -> dict:
    with _config_lock:
        config = dict(_config)
        provider = _config_provider
    if provider is not None:
        try:
            overrides = provider() or {}
        except Exception:
            overrides = {}      # a broken provider keeps the pushed config
        config.update({k: v for k, v in overrides.items() if k in config})
    return config


def _no_engine_note(config, captured: str) -> list:
    """The warning for a page answered without translation: names the
    engine when one is chosen but has no key, never the key itself."""
    name = (config.get("engine") or "").strip()
    if name and (config.get("api_key") or "").strip():
        return ["warning", f"the extension's translation engine ({name}) couldn't be started, "
                           f"so only the original text was {captured}"]
    if name:
        lacks = "is not set up" if name == "openai_compatible" else "has no key saved"
        return ["warning", f"the extension's translation engine ({name}) {lacks} in "
                           f"Settings, so only the original text was {captured}"]
    return ["warning", "no translation engine is configured in Settings, so "
                       f"only the original text was {captured}"]


def _build_engine(config):
    """The engine, or None when nothing is configured. Built per request
    rather than cached, so changing the key in Settings takes effect on
    the next page without a restart."""
    name = (config.get("engine") or "").strip()
    if not name:
        return None
    if not (config.get("api_key") or "").strip() and name != "ollama":
        return None
    from engine_backends import engine_registry
    try:
        return engine_registry.get_engine(
            name, config.get("api_key") or "",
            model=config.get("model") or None,
            free_tier=bool(config.get("free_tier")) and name == "gemini",
            base_url=config.get("base_url") if name == "ollama" else None)
    except Exception:
        # "Is an engine available?" is also what /health answers, so an
        # engine name this build doesn't know must read as "none
        # configured" rather than failing the health check itself.
        return None


# -- the work ----------------------------------------------------------
def failure_detail(e: Exception, member: bool) -> str:
    """Shown in a page's notes. A household member's token gets fixed text:
    an engine or detector error can name a host, a path or the model, which
    belong to the owner's PC. The detail stays in the log."""
    from engine_backends import shared as engine_shared
    if not member:
        return engine_shared.redact_secrets(str(e))
    page_capture_checks.log_page_failure(e)
    return "the engine did not answer"


def _detect_backend(config: dict, language: str | None = None) -> str:
    from services import settings_service
    return settings_service.resolve_detect_backend(config.get("detect_backend") or "auto", language)


def _read_with(notes, detect_backend: str, ocr_backend) -> str:
    """Names the detector and reader that read a page, so a bad-page report can say what made it
    even when nothing fell back (a fallback gets its own warning from _detect_notes)."""
    from scanlate import scanlate_koharu
    fell_back = detect_backend == "koharu" and any(
        scanlate_koharu.FALLBACK_SENTENCE in str(n[1]) for n in notes or [])
    detector = "ml" if fell_back else detect_backend
    return f"Read with detector {detector}, reader {ocr_backend or 'default'}."


def _detect_notes(notes, member: bool, backend: str) -> list:
    from engine_backends import shared as engine_shared
    from scanlate import scanlate_detect, scanlate_koharu
    notes = notes or []
    # The detector's timing line and the areas left out on purpose are for the PC owner's troubleshooting,
    # not a reader's problem.
    shown = [[n[0], "some text may not have been read" if member
              else engine_shared.redact_secrets(str(n[1]))] for n in notes
             if not (member and str(n[1]).startswith((scanlate_koharu.STATS_PREFIX, "Left out ")))]
    if backend == "koharu" and any(scanlate_koharu.FALLBACK_SENTENCE in str(n[1]) for n in notes):
        backend = "auto"
    if backend == "auto" and not scanlate_detect.bubble_ml_weights_cached():
        shown.append(["warning", scanlate_detect.ML_MISSING_NOTE])
    return shown


def _title_reads_right_to_left(language: str, drama) -> bool | None:
    """Whether the title's pages read right to left; None with no drama (an overlay-only read), which
    leaves it to the language as before."""
    from scanlate import scanlate_tuning
    return scanlate_tuning.reads_right_to_left(language, drama.get("media_type")) if drama else None


def _page_source_language(drama, requested, source_url: str = ""):
    """The title's language, else the sender's, else the one Quick read's source adapter or
    memory of the title gives. The phone and the extension send none for Quick read, and a
    Japanese or Korean page once went to the Chinese reader and a "Chinese manga" prompt."""
    from services import quick_read_cache
    return ((drama or {}).get("source_language")
            or (requested or "").strip()
            or (quick_read_cache.source_language(source_url) if source_url else "")
            or (quick_read_cache.title_memory(quick_read_cache.title_key(source_url)).get("language")
                if source_url else "")
            or "zh")


def _learn_page_language(bubbles, language: str, source_url: str) -> str:
    """The language a guessed page turned out to be written in: kana read by the Chinese reader
    means Japanese. It is kept for the title, so its next pages go to the right reader."""
    from services import quick_read_cache
    from sources.front_door import detect_language
    found = detect_language("\n".join(b.get("source_text") or "" for b in bubbles))
    if not source_url or found not in ("ja", "ko", "zh") or found == language:
        return language
    title = quick_read_cache.title_key(source_url)
    quick_read_cache.remember_title(title, {**quick_read_cache.title_memory(title), "language": found})
    return found


# Quick read is timed per page, so the extra caption pass runs only on pages with
# few balloons: title pages, banners and splash art. A cap of 8 added about a third to the
# time per page on a real chapter and found no extra captions, so it stays at 4.
_ART_CAPTION_MAX_REGIONS = 4


def _reads_art_captions(lang: str, ocr_backend) -> bool:
    """Title logos and banners drawn on the art have no balloon, so without this the
    detector boxes a fragment of them and the rest stays untranslated. Only the
    OCR backends that read whole-page lines can find them; with another (manga-ocr, the
    Japanese default) the lines come from RapidOCR's page models when they are already on
    disk, and otherwise the pass would add a failure note to every page."""
    from image_ocr import ocr
    from scanlate.scanlate import caption_line_backend
    return caption_line_backend(lang, ocr_backend or ocr.auto_ocr_backend(lang)) is not None


def _store_page(drama_id: int, data: bytes, ext: str):
    """Lands the image in the drama through the same import path
    Scanlate's own upload uses, and returns its new page row."""
    import db
    from sources import pipeline
    # The id comes from the import itself: other writers add pages without
    # this module's lock, so "the last page" could be theirs, and a rollback
    # of it would delete their page.
    ids = []
    added = pipeline.add_page_images(drama_id, [(data, ext)], ids_out=ids)
    if not added or not ids:
        raise EndpointError(500, "the image could not be saved as a page")
    page = db.get_page(ids[0], drama_id)
    if page is None:
        raise EndpointError(500, "the image could not be saved as a page")
    return page


def _page_extras(drama, config: dict, engine, image: bytes, bubbles=(), language: str = "",
                 glossary=None, reread: bool = False, split: dict | None = None) -> dict:
    """Character notes and the page picture, as a Scanlate run sends them, with the built-in
    comic glossary's entries for this page appended to the notes. `reread` first gives
    hard-to-read text a second look with the picture model (page_reread_service), before the
    glossary is matched against it. A failure here only costs that quality, never the
    translation."""
    from services import comic_fixes_service, comic_glossary_service, extension_service, page_reread_service
    language = _page_source_language(drama, language)
    try:
        extras = extension_service.page_extras(drama, config, engine, image)
    except Exception:
        extras = {}
    if reread:
        reread_started = time.monotonic()
        try:
            changed = page_reread_service.reread(bubbles, image, language,
                                                 (extras.get("page_image") or {}).get("readers"))
        except Exception:
            changed = 0
        if changed:
            # OCR often garbles a faint site stamp past recognition, so the flagging before this
            # point lets it through, and the picture model then reads it correctly, which would
            # send the stamp to translation as a line of dialogue.
            from scanlate.scanlate_watermark import flag_site_marks
            flag_site_marks(bubbles)
        if split is not None:
            # Whether the reread changed anything decides if translating beside it would pay off.
            split["reread"] = round(time.monotonic() - reread_started, 2)
            split["reread_changed"] = changed
    try:
        extras["character_notes"] = comic_glossary_service.with_reference(
            extras.get("character_notes", ""), language, bubbles, glossary)
    except Exception:
        pass
    if drama:
        extras["character_notes"] = comic_fixes_service.with_fixes(
            extras.get("character_notes", ""), drama, bubbles)
    return extras


def _lines_without_english(bubbles) -> list:
    """The lines translation should have covered but left empty: text read, not skipped, not a
    sound effect left to the art. A partly answered reply (a short line, a name the model dropped)
    ends up here."""
    from scanlate import scanlate_regions
    return [b for b in bubbles
            if not b.get("skip") and not scanlate_regions.region_excluded_from_auto(b)
            and (b.get("source_text") or "").strip() and not (b.get("translated_text") or "").strip()]


def _is_cover_page(bubbles) -> bool:
    """A page of at most two lettered regions and no balloon: a cover or title page, whose logo is
    shown as drawn instead of spending a translation and a redraw on it."""
    from scanlate import scanlate
    return len(bubbles) <= 2 and not any(
        b.get("kind") in scanlate.BALLOON_KINDS and (b.get("source_text") or "").strip() for b in bubbles)


def _leave_cover_raw(bubbles, cover_confirmed: bool) -> bool:
    """Marks a cover's regions as left alone, except story captions on a guessed cover: a splash first
    page can hold a told sentence, which a title or logo beside it does not. Returns whether anything is
    left to translate."""
    from scanlate import scanlate_regions
    told = [] if cover_confirmed else [b for b in bubbles if not b.get("skip")
                                       and scanlate_regions.reads_as_story_sentence(b.get("source_text"))]
    for b in bubbles:
        if not any(b is t for t in told):
            b["skip"] = True   # counted as left alone on purpose, so the page is cached as complete
    return bool(told)


def _translate_read_page(bubbles, config, drama, drama_id, source_url, notes, member,
                         image: bytes = b"", in_order: bool = True, language: str = "",
                         turn=page_turns.UNORDERED, cover: bool = False,
                         split: dict | None = None, cover_confirmed: bool = False) -> float:
    """Translates a freshly read page, asks once more for any lines left empty, and returns the
    seconds spent. Notes are appended for a failure, no engine, or lines still empty after the
    retry, so they are counted rather than silently shown as the source text. `in_order=False`
    does not wait for the title's previous page (page_turns.translate_in_chain)."""
    import db
    from scanlate import scanlate_translate
    from services import quick_read_cache, quick_read_keep
    engine = _build_engine(config)
    if quick_read_keep.enabled():
        quick_read_keep.note_read(bubbles)
    turn.keep(bubbles)
    language = _page_source_language(drama, language, source_url)
    if not (in_order or drama or quick_read_cache.source_language(source_url)):
        language = _learn_page_language(bubbles, language, source_url)
    if not bubbles:
        return 0.0
    # A cover the person confirmed is left raw whatever it holds; a guessed one only when it has no balloon.
    if (cover_confirmed or (cover and _is_cover_page(bubbles))) and not _leave_cover_raw(bubbles, cover_confirmed):
        return 0.0
    if engine is None:
        notes.append(_no_engine_note(config, "read"))
        return 0.0
    started = time.monotonic()
    glossary = (db.list_run_glossary_terms(drama) or None) if drama else None
    usage = _usage_cb(drama, config, engine)
    # A stored page already saved its read, so a corrected reading would disagree with the copy
    # the library keeps; only a page nothing is saved for (Quick read) gets the second look.
    extras_started = time.monotonic()
    extras = _page_extras(drama, config, engine, image, bubbles, language, glossary,
                          reread=not in_order, split=split)
    if split is not None:
        split["extras"] = round(time.monotonic() - extras_started, 2)
    extras["previous_lines"] = turn.previous_lines()
    # The prompt names the page's language; a Quick read page has no title to take it from.
    meta = drama or {"source_language": language or "zh"}
    title = "" if in_order else quick_read_cache.title_key(source_url)
    chain_url = title or source_url
    if title:
        # Pages read side by side, and the next chapter of the same title, start from the names
        # and pronouns earlier pages settled; kept on disk as long as Quick read's page cache.
        page_turns.seed_title_memory(drama_id, chain_url, quick_read_cache.title_memory(title))
    try:
        page_turns.translate_in_chain(drama_id, chain_url, bubbles, engine, meta, glossary, usage,
                                      wait_for_turn=in_order, **extras)
    except Exception as e:
        # The OCR text is still real and still useful, so it is returned rather than thrown
        # away -- the same choice the Scanlate pipeline makes on this failure.
        notes.append(["warning", f"translation failed ({failure_detail(e, member)}); "
                                 "the source text below was still read"])
    if title:
        learned = page_turns.title_memory(drama_id, chain_url)
        if learned["names"] or learned["cast"]:
            quick_read_cache.remember_title(title, {**quick_read_cache.title_memory(title), **learned})
    missing = _lines_without_english(bubbles)
    if missing:
        from applog import get_logger
        # A second engine call is a page's slowest case; the log says how often it happens.
        get_logger().info("Extension page: %d of %d lines came back empty, asking again",
                          len(missing), len(bubbles))
        retry_started = time.monotonic()
        failed = False
        for attempt in range(2):
            # Gemma leaves the same lines out of a group again, so the second ask sends each
            # line alone, as a Scanlate run does (scanlate_translate.retry_missing_regions).
            groups = [missing] if attempt == 0 else [[b] for b in missing[:scanlate_translate._MAX_SOLO_RETRIES]]
            for group in groups:
                try:
                    scanlate_translate.translate_page_bubbles(
                        group, engine, meta, previous_context="", glossary_terms=glossary,
                        usage_cb=usage, character_notes=extras.get("character_notes", ""),
                        previous_lines=extras["previous_lines"], summary=in_order,
                        # Only the first retry pays for the picture: a second one would double the slowest case.
                        page_image=extras.get("page_image") if attempt == 0 else None)
                except ValueError:
                    continue  # part of the answer was applied, or none; the rest is asked again
                except Exception:
                    failed = True  # the first call's own note already says why; this is a second chance only
                    break
            # A lone line was already asked alone, with the picture; asking it again without one adds little.
            lone = len(groups[0]) == 1 and attempt == 0
            missing = _lines_without_english(bubbles)
            if failed or not missing or lone:
                break
        if split is not None:
            split["retry"] = round(time.monotonic() - retry_started, 2)
        left = len(_lines_without_english(bubbles))
        if left:
            notes.append(["warning", f"{left} line{'s' if left != 1 else ''} still had no "
                                     "translation after a retry"])
    return time.monotonic() - started


def _translate_missing(saved: list, page_id: int, drama: dict | None, drama_id, source_url: str,
                       config: dict, member: bool = False, image: bytes = b"",
                       language: str = "") -> list:
    """Fills only the untranslated bubbles of a stored page. Returns notes."""
    import db

    missing = [b for b in saved if not (b.get("translated_text") or "").strip()]
    if not missing:
        return []
    engine = _build_engine(config)
    if engine is None:
        return [["warning", "already in the library; translate it in Scanlate"]]
    glossary = (db.list_run_glossary_terms(drama) or None) if drama else None
    originals = page_capture_checks.snapshot_texts(missing)
    try:
        page_turns.translate_in_chain(drama_id, source_url, missing, engine, drama, glossary,
                                      _usage_cb(drama, config, engine),
                                      **_page_extras(drama, config, engine, image, missing, language,
                                                     glossary))
    except Exception as e:
        # A partial answer is already in the dicts; keep those lines, as a first read does.
        return ([["warning", f"translation failed ({failure_detail(e, member)})"]]
                + page_capture_checks.save_filled_translations(page_id, missing, originals))
    return page_capture_checks.save_filled_translations(page_id, missing, originals)


def _stored(page: dict | None, drama_id) -> tuple[dict, int]:
    """The page the store branch found or saved, and its drama id; only that
    branch waits on or reuses another capture's read, so None is a bug here."""
    if page is None or drama_id is None:
        raise EndpointError(500, "the page could not be found")
    return page, int(drama_id)


def _drama_or_404(drama_id):
    """The drama row, None when no id was sent; a missing one, or an id
    past sqlite's range (2**63, or 1e999 parsed as inf), is a 404."""
    import db

    if not drama_id:
        return None
    try:
        drama = db.get_drama(int(drama_id))
    except (TypeError, ValueError, OverflowError):
        drama = None
    if drama is None:
        raise EndpointError(404, "no such drama")
    return drama


def _remove_quietly(path) -> None:
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


def _overlay_typeset(image_path: str, bubbles: list, notes: list, member: bool,
                     style=None, max_width: int | None = None, split: dict | None = None) -> str:
    """The cleaned, typeset page as a data: URL for an overlay-only page (nothing is
    stored, so there is no library page to render from), or "" when it cannot be sent.
    The page keeps its plain boxes then, so a failure here only costs the nicer picture.
    Reads no detector or OCR model, so it holds TYPESET_LOCK, not PIPELINE_LOCK."""
    from scanlate import scanlate_render
    from services import settings_service
    if not any((b.get("translated_text") or "").strip() and not b.get("skip") for b in bubbles):
        return ""
    out_path = storage.new_partial_file("typeset", ".png")
    try:
        wait_started = time.monotonic()
        with TYPESET_LOCK:
            if split is not None:
                split["typeset_wait"] = round(time.monotonic() - wait_started, 2)
            scanlate_render.process_page(image_path, bubbles, out_path,
                                         match_color=bool(settings_service.get("scanlate_match_text_color")),
                                         gloss_art=bool(settings_service.get("scanlate_sfx_gloss")),
                                         # Read back at once as a JPEG and deleted, so pack fast.
                                         png_compress_level=1,
                                         **({"look": style} if style else {}))
        return page_capture_checks.jpeg_data_url(out_path, max_width)
    except Exception as e:
        page_capture_checks.log_page_failure(e)
        notes.append(["warning", "typeset failed: " + ("the page was kept" if member else
                     f"{type(e).__name__}; the page was kept")])
        return ""
    finally:
        _remove_quietly(out_path)


def _overlay_keeping_read(image_path, bubbles, notes, member, style, max_width, seconds) -> tuple[str, dict]:
    """(typeset page, the read: its regions and notes as they stood before drawing). process_page changes
    the regions it is given, so the read is kept before it runs; a later redraw at another Look or width
    starts from it, because the response drops most of their fields. The notes are taken before the
    drawing adds its own, so whether a read is worth keeping never depends on how the drawing went."""
    from services import quick_read_keep
    kept = {"regions": quick_read_keep.plain(bubbles), "notes": quick_read_keep.plain(notes)}
    started = time.monotonic()
    picture = _overlay_typeset(image_path, bubbles, notes, member, style, max_width, seconds)
    seconds["typeset"] = round(time.monotonic() - started, 2)
    return picture, kept


def reletter(data: bytes, content_type: str, bubbles: list, style=None, max_width: int | None = None) -> tuple[str, list]:
    """(typeset page as a data: URL or "", notes) for a page already read: the kept regions are
    erased and lettered again with this Look and width, with no detector, OCR or translation.
    The bytes are made upright the way translate_image does, so the regions still fit them."""
    import copy
    sniffed = page_capture_checks.sniff_image(data)
    if sniffed[1] is not None:
        raise EndpointError(*sniffed[1])
    data, ext = page_capture_checks.upright(data, sniffed[0])
    fd, temp_path = tempfile.mkstemp(suffix=ext, prefix="baihe_page_")
    notes: list = []
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        # A copy: the regions came from a cache entry that later redraws start from too.
        picture = _overlay_typeset(temp_path, copy.deepcopy(bubbles), notes, True, style, max_width)
    finally:
        _remove_quietly(temp_path)
    return picture, notes


@contextlib.contextmanager
def _timed_entry(seconds: dict, key: str, *contexts):
    """Enters `contexts` in order and records under `key` how long that took. Pages read side by
    side queue on these turns and locks, so a page's own step time hides the wait."""
    started = time.monotonic()
    with contextlib.ExitStack() as stack:
        entered = tuple(stack.enter_context(c) for c in contexts)
        seconds[key] = round(time.monotonic() - started, 2)
        yield entered


def _confirmed_cover_page(data: bytes, turn, drama_id) -> dict:
    """A page the person called a cover is shown as drawn, so it is not read at all: the read would
    only load the models cold for a picture that is left raw, and the title text it found would be
    handed to the next page as story context. Nothing is stored for it, so no page row is skipped."""
    with turn.reading():
        turn.keep([])
    width, height = page_capture_checks.image_size(data)
    return {"width": width, "height": height, "regions": [], "notes": [], "read_with": "",
            "drama_id": int(drama_id) if drama_id else None, "page_id": None, "stored": False,
            "untranslated_lines": 0, "seconds": {"read": 0.0, "translate": 0.0}}


def _reader_for_page(chosen, lang: str):
    """(backend, interim): a page read never waits on the reader's download, so with none chosen the older
    reader reads it while one download runs in the background."""
    if chosen is not None:
        return chosen, False
    from image_ocr import ocr
    backend = ocr.reader_while_hayai_downloads(lang)
    return backend, backend is not None


def _write_page_temp(data: bytes, ext: str, screen: bool) -> str:
    """The picture as a temp file the pipeline can read several times. A screen picture can hold any
    app, so it gets a folder of its own that start-up empties whatever its age, and a crash mid-read
    cannot leave it behind for a day."""
    import tempfile

    import storage
    fd, path = tempfile.mkstemp(suffix=ext, prefix="baihe_page_", dir=storage.screen_temp_dir() if screen else None)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    return path


def translate_image(data: bytes, content_type: str, drama_id=None,
                    source_url: str = "", source_language: str = "",
                    store: bool = True, member: bool = False, typeset: bool = False,
                    typeset_style=None, turn=page_turns.UNORDERED,
                    typeset_max_width: int | None = None, cover: bool = False, cut_edges=(), cover_confirmed: bool = False, name_memory=None,
                    screen: bool = False) -> dict:
    """One image, end to end: detect + OCR + translate, optionally stored
    into a drama first so the library keeps the real page and its
    bubbles.

    Detection and OCR run under `_PIPELINE_LOCK` -- see this module's
    docstring on `scanlate`'s unlocked model caches. Translation does not.
    `turn` (a `page_turns.PageOrder` turn) orders reading and translating
    against the other pages of the same request. See `leave_cut_lines` for `cut_edges`.
    """
    import db
    if not data:
        raise EndpointError(400, "the image was empty")
    if len(data) > MAX_IMAGE_BYTES:
        raise EndpointError(413, f"image is larger than {MAX_IMAGE_BYTES // (1024 * 1024)}MB")
    sniffed = page_capture_checks.sniff_image(data)
    if sniffed[1] is not None:
        raise EndpointError(*sniffed[1])
    data, ext = page_capture_checks.upright(data, sniffed[0])
    drama = _drama_or_404(drama_id)

    if cover_confirmed and not store:
        return _confirmed_cover_page(data, turn, drama_id)
    config = get_translation_config()
    notes = []
    page: dict | None = None
    newly_stored, reused_rev = False, 0
    temp_path = None
    typeset_image, kept_read, interim_reader = "", None, False

    reuse_saved = busy = claim = None
    read_seconds = 0.0
    seconds = {}
    try:
        # The discard runs before the lock is released, while no other
        # request can have seen the page.
        with _timed_entry(seconds, "read_wait", turn.reading(), PIPELINE_LOCK, page_turns.discard_on_failure(drama_id)) as (_, _, added):
            if store and drama is not None and drama_id is not None:
                page = page_capture_checks.page_with_same_bytes(int(drama_id), data)
                if page is None:
                    newly_stored = True
                    page = _store_page(int(drama_id), data, ext)
                    added.append(page["id"])
                else:
                    # Re-reading would replace bubbles the person corrected in
                    # Scanlate; a page without bubbles has nothing to lose.
                    # Capture sends no chapter labels, so an identical page
                    # shared by two chapters (credits) is reused, not added.
                    # Rev before bubbles: a write in between fails the rev check.
                    reused_rev = int((db.get_page(page["id"]) or {}).get("rev") or 0)
                    reuse_saved = db.load_bubbles(page["id"]) or None
                if reuse_saved is None:
                    image_path = os.path.join(db.drama_dir(int(drama_id)), page["filename"])
                # Claimed under the lock, where a re-capture looks the page up.
                busy, mine = page_turns.claim_page(page["id"])
                claim = (page["id"], mine) if mine else None
            else:
                # Overlay-only: the person is reading, not importing, so the
                # bytes never enter the library. Cleaned up below whatever
                # happens, since the pipeline reads it several times.
                temp_path = _write_page_temp(data, ext, screen)
                image_path = temp_path
                if store and drama is None:
                    notes.append(["warning", "no drama chosen, so this page was not saved"])

            if reuse_saved is None and busy is None:
                lang = _page_source_language(drama, source_language, source_url)
                ocr_backend, interim_reader = _reader_for_page(config.get("ocr_backend") or None, lang)
                read_started = time.monotonic()
                bubbles, detect_notes = _detect_and_ocr_page(
                    image_path, lang,
                    detect_backend=(detect_backend := _detect_backend(config, lang)),
                    hf_token=config.get("hf_token") or None,
                    ocr_backend=ocr_backend,
                    art_captions=_reads_art_captions(lang, ocr_backend),
                    art_captions_max_regions=_ART_CAPTION_MAX_REGIONS,
                    art_caption_stamps=False, small_sound_words=True,
                    tesseract_cmd=config.get("tesseract_cmd") or None,
                    page_id=(page or {}).get("id"), right_to_left=_title_reads_right_to_left(lang, drama), name_memory=name_memory)
                read_seconds = time.monotonic() - read_started
                page_capture_checks.leave_cut_lines(bubbles, cut_edges, data)
                # Saved before release so a re-capture or Redo finds the read.
                if page is not None:
                    read_notes = page_capture_checks.save_read_bubbles(
                        page["id"], bubbles, newly_stored, reused_rev)
                    stored_bubbles = [] if read_notes else db.load_bubbles(page["id"])

        # Only detection and OCR touch the shared model caches; an LLM call
        # under the lock would stall every other page and a Cancel. From here
        # on a failure keeps the page: a re-capture fills what is missing.
        if busy is not None:
            page, drama_pk = _stored(page, drama_id)
            # Byte-identical, so the other capture's read stands for this one
            # even when it found no text.
            reuse_saved, mine = page_turns.await_other_capture(page["id"], busy)
            if mine is None:
                return page_capture_checks.reused_page_response(
                    data, reuse_saved, [page_turns.STILL_TRANSLATING_NOTE],
                    drama_pk, page["id"], len(_lines_without_english(reuse_saved)))
            claim = (page["id"], mine)
        if reuse_saved is not None:
            page, drama_pk = _stored(page, drama_id)
            with turn.translating():
                reuse_notes = _translate_missing(reuse_saved, page["id"], drama, drama_id, source_url,
                                                 config, member, image=data, language=source_language)
            return page_capture_checks.reused_page_response(
                data, reuse_saved, reuse_notes, drama_pk, page["id"], len(_lines_without_english(reuse_saved)))

        # Detector/OCR notes can quote a Hugging Face download error;
        # the saved HF token now reaches that call, so redact them.
        notes.extend(_detect_notes(detect_notes, member, detect_backend))
        with _timed_entry(seconds, "translate_wait", turn.translating()):
            translate_seconds = _translate_read_page(bubbles, config, drama, drama_id, source_url,
                                                     notes, member, data, store, source_language, turn, cover, seconds, cover_confirmed=cover_confirmed)
        if typeset and temp_path and page is None:
            typeset_image, kept_read = _overlay_keeping_read(
                temp_path, bubbles, notes, member, typeset_style, typeset_max_width, seconds)
        if page is not None:
            notes.extend(read_notes)
            notes.extend(page_capture_checks.save_translations_of_read(
                page["id"], stored_bubbles, bubbles))
    finally:
        _remove_quietly(temp_path)
        if claim is not None:
            page_turns.release_page(*claim)

    width, height = page_capture_checks.image_size(data)
    return {
        **({"typeset": True, "typeset_image": typeset_image} if typeset_image else {}),
        **({"_kept_read": kept_read} if kept_read is not None else {}), **({"_interim_reader": True} if interim_reader else {}),
        "width": width, "height": height,
        "regions": page_capture_checks.regions_for_response(bubbles, data),
        "notes": notes,
        "drama_id": int(drama_id) if drama_id else None,
        "page_id": (page or {}).get("id"),
        "stored": page is not None, "read_with": _read_with(detect_notes, detect_backend, ocr_backend),
        "untranslated_lines": len(_lines_without_english(bubbles)),
        "seconds": {"read": round(read_seconds, 2), "translate": round(translate_seconds, 2),
                    **seconds},
    }


def translate_text_block(text: str, source_language: str, target_language: str,
                         store: bool = True, user_id=None, member: bool = False) -> dict:
    """A raw block of page text (text-capture mode), run through
    the same `standalone.standalone_translate` pipeline as the
    app's Standalone translate tool -- reused exactly, not reimplemented,
    per this module's own "one pipeline" rule. This function is the text
    equivalent of `translate_image`: it does not detect or OCR anything,
    since the extension already sends real text rather than pixels, so it
    goes straight to translation.

    Uses the same globally-configured engine as the image routes (pushed
    in from Settings -> Browser extension); the extension itself picks no
    engine and holds no key of its own.
    """
    import db
    from novel import novel_text
    from engine_backends import standalone

    # A captured page includes the site's own notices above and below the chapter.
    text = novel_text.drop_page_notices(text)
    config = get_translation_config()
    notes = []
    engine = _build_engine(config)
    if engine is None:
        notes.append(_no_engine_note(config, "captured"))
        return {"source_text": text, "translated_text": "", "engine": None,
                "source_language": source_language, "target_language": target_language,
                "notes": notes, "saved_to_history": False}

    ok, message = standalone.standalone_direction_support(
        engine.name, source_language, target_language)
    if not ok:
        raise EndpointError(422, message or "")
    if message:
        notes.append(["warning", message])

    translated_text = ""
    try:
        # Cap and usage log apply here too.
        from services import translate_service
        translated_text, stopped = translate_service.translate_metered(
            engine, config["engine"], text, source_language, target_language)
        if stopped:
            notes.append(["warning", stopped])
    except standalone.UnsupportedDirectionError as e:
        raise EndpointError(422, str(e)) from None
    except Exception as e:
        # The captured text is still real and still useful, so it is
        # returned rather than thrown away -- the same choice
        # translate_image makes on this failure.
        notes.append(["warning", f"translation failed ({failure_detail(e, member)}); "
                                 "the captured text below was still read"])

    saved = False
    if store and translated_text:
        db.save_translate_history(source_language, target_language,
                                  config.get("engine") or "unknown", text, translated_text,
                                  user_id=user_id)
        saved = True

    return {
        "source_text": text,
        "translated_text": translated_text,
        "engine": config.get("engine"),
        "source_language": source_language,
        "target_language": target_language,
        "notes": notes,
        "saved_to_history": saved,
    }


def _usage_cb(drama, config, engine):
    """Cost logging, matching the Scanlate run's own usage_cb. A page sent with
    no drama is logged without one: the monthly cap sums every row."""
    from engine_backends import paid_calls
    name = config.get("engine") or "unknown"
    return paid_calls.usage_logger((drama or {}).get("id"), name, engine, "extension_translate")


def _start_from_link(route: str, payload: dict) -> dict:
    """/video and /live for the PC's own extension: what the device-token routes do, as the PC owner.
    Only the link is sent, so the run uses no saved logins, as from any other device."""
    from lib.errors import ForbiddenError
    from services import auth_service, extension_bridge_service, live_service
    from services.extension_novel_service import _BRIDGE_PRINCIPAL
    # The queue checks each step's permissions (an edited step needs lines.edit), so the owner
    # needs them all, as api.auth's local owner has.
    owner = {**_BRIDGE_PRINCIPAL, "is_admin": True, "permissions": list(auth_service.PERMISSIONS)}
    try:
        if route == "/video":
            return extension_bridge_service.send_video(payload, owner, holds_paid=True)
        return extension_bridge_service.start_live(extension_bridge_service.live_choices(payload),
                                                   live_service.default_engine(), None, owner)
    except ForbiddenError as e:
        raise EndpointError(403, e.message) from None


# -- HTTP --------------------------------------------------------------
class _Handler(BaseHTTPRequestHandler):
    server_version = "BaihePageServer/1.0"
    protocol_version = "HTTP/1.1"
    # socketserver reads this per connection: without it a peer that
    # opens a socket and then stops talking holds a worker thread for
    # ever, which is the standing "a hung peer must never leave work
    # stuck" rule applied to the server side.
    timeout = REQUEST_TIMEOUT_SECONDS

    # -- helpers -------------------------------------------------------
    def _client_is_local(self) -> bool:
        host = (self.client_address[0] if self.client_address else "") or ""
        # ::ffff:127.0.0.1 is the IPv4-mapped form a dual-stack socket
        # reports; anything else is not this machine.
        return host in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _check_access(self):
        if self.server is not _server:
            # A keep-alive connection accepted before stop_server() would
            # otherwise go on serving after the bridge was turned off.
            raise EndpointError(503, "the extension bridge is turned off: switch on 'Extension bridge' in Baihe's Settings > Browser extension")
        if not self._client_is_local():
            raise EndpointError(403, "this endpoint only answers requests from this computer")
        if not _token_matches(self.headers.get(TOKEN_HEADER, ""), load_or_create_token()):
            raise EndpointError(401, "a valid token header is required; copy it from Settings")

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise EndpointError(400, "a valid Content-Length is required") from None
        if length <= 0:
            raise EndpointError(400, "the request body was empty")
        if length > MAX_BODY_BYTES:
            raise EndpointError(413, f"request is larger than "
                                     f"{MAX_BODY_BYTES // (1024 * 1024)}MB")
        body = self.rfile.read(length)
        if len(body) != length:
            raise EndpointError(400, "the request body was shorter than its Content-Length")
        return body

    def _send_json(self, status: int, payload: dict):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        # Deliberately no Access-Control-Allow-Origin: see this module's
        # docstring. A page that could read this could drive the app.
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _stream_pages(self, payload, images):
        """/pages as one JSON line per page as it finishes, then a last line with the rest of the
        answer (extension_bridge_service.streamed_lines), so the extension draws each page without
        waiting for the batch. Nothing is sent until the first line, so a refusal before any page
        is still an ordinary error answer; after that only a last {"error"} line can say so."""
        from services import extension_bridge_service
        state = {"started": False, "gone": False}

        def write(line: dict):
            if state["gone"]:
                return
            try:
                if not state["started"]:
                    # Started even if these writes fail, so no error answer is sent after them.
                    state["started"] = True
                    # No length is known up front, so the end of the body is the end of the connection.
                    self.close_connection = True
                    self.send_response(200)
                    self.send_header("Content-Type", extension_bridge_service.STREAM_CONTENT_TYPE)
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "close")
                    self.end_headers()
                self.wfile.write(json.dumps(line).encode("utf-8") + b"\n")
                self.wfile.flush()
            except OSError:
                state["gone"] = True   # the extension stopped listening; the run goes on

        try:
            extension_bridge_service.streamed_lines(payload, images, write)
        except EndpointError as e:
            if not state["started"]:
                raise
            write({**e.answer(), "status": e.status})
        except Exception:
            if not state["started"]:
                raise
            write({"error": "the app failed to answer this request", "status": 500})

    def _fail(self, error):
        # Keep-alive is on (HTTP/1.1), and a refusal usually happens
        # *before* the request body has been read -- an unauthenticated
        # POST is rejected on its headers alone. Leaving that body in the
        # socket would desync the connection: the next request on it
        # would be parsed starting mid-body. Closing is both simpler and
        # safer than reading megabytes we've already decided to refuse.
        self.close_connection = True
        self._send_json(error.status, error.answer())

    # -- routes --------------------------------------------------------
    def do_GET(self):
        from services import extension_bridge_service
        try:
            self._check_access()
            if self.path.split("?")[0] != "/health":
                raise EndpointError(404, "unknown endpoint")
            self._send_json(200, extension_bridge_service.health_payload(app_port=_app_port))
        except EndpointError as e:
            self._fail(e)
        except Exception:
            self._fail(EndpointError(500, "the app failed to answer this request"))

    def do_POST(self):
        from services import extension_bridge_service
        try:
            self._check_access()
            route = self.path.split("?")[0]
            if route not in ("/page", "/pages", "/text", "/novel", "/title", "/cancel", "/capture-summary", "/subs",
                             "/video", "/live"):
                raise EndpointError(404, "unknown endpoint")
            payload = extension_bridge_service.parse_json(self._read_body())
            if route in ("/video", "/live"):
                self._send_json(200, _start_from_link(route, payload))
                return
            if route == "/subs":
                from services import extension_subs_service
                self._send_json(200, extension_subs_service.subs_for_page(payload))
                return
            if route == "/capture-summary":
                self._send_json(200, extension_bridge_service.record_capture_summary(payload))
                return
            if route == "/cancel":
                self._send_json(200, extension_bridge_service.cancel_run(payload))
                return
            if route == "/title":
                from services import extension_title_service as titles
                self._send_json(200, titles.resolve_from_bridge(payload))
                return
            if route in ("/text", "/novel"):
                from services import extension_novel_service as novel
                run = extension_bridge_service.run_text if route == "/text" else novel.save_from_bridge
                self._send_json(200, run(payload))
                return
            images = payload.get("images")
            extension_bridge_service.validate_image_batch(route == "/page", images)
            if route == "/pages" and payload.get("stream") is True:
                self._stream_pages(payload, images)
                return
            self._send_json(200, extension_bridge_service.run_images(payload, images))
        except EndpointError as e:
            self._fail(e)
        except Exception:
            # Never surface a raw traceback: it can carry paths, and a
            # header value could reach a log through it.
            self._fail(EndpointError(500, "the app failed to answer this request"))

    def do_OPTIONS(self):
        # No preflight is answered, on purpose. Without one, no web page
        # can ever get the browser's permission to send this endpoint's
        # token header cross-origin -- which is what stops any open tab
        # from driving the app. The extension's service worker does not
        # need a preflight, because `host_permissions` covers it.
        self._fail(EndpointError(405, "cross-origin requests are not accepted"))

    # -- logging -------------------------------------------------------
    def log_message(self, fmt, *args):
        """Routed through the app's own logger, and deliberately without
        the request line: a path is the one place a caller could put a
        token, and this repo's rule is that nothing token-shaped reaches
        a log. Only the method, status and peer are recorded."""
        try:
            from applog import get_logger
            get_logger().info("page_server %s %s from %s",
                              getattr(self, "command", "?"),
                              args[1] if len(args) > 1 else "?",
                              self.client_address[0] if self.client_address else "?")
        except Exception:
            pass

    def log_error(self, fmt, *args):
        self.log_message(fmt, *args)


def serve(port: int, generation=None):
    class BridgeServer(ThreadingHTTPServer):
        # On Windows SO_REUSEADDR lets a second process bind a port that is already
        # listening, so two Baihe installs (live and a test copy) both "owned" 8756 and a
        # request reached either one. Without it the second bind fails and says so.
        allow_reuse_address = sys.platform != "win32"

    server = BridgeServer(("127.0.0.1", port), _Handler)
    server.timeout = REQUEST_TIMEOUT_SECONDS
    # Daemon handler threads are not joined by server_close(), so stopping
    # never waits on an in-flight OCR run.
    server.daemon_threads = True
    global _server
    with _server_lock:
        if generation is not None and generation != _server_generation:
            server.server_close()
            return
        _server = server
    server.serve_forever()


def ensure_server_started(port: int = DEFAULT_PORT) -> bool:
    """Starts the endpoint once per process, on a daemon thread -- the same
    shape `services/chapter_check_service.py`'s `ensure_scheduler_started` uses, and
    idempotent, so a repeat call is safe.

    Returns True if this call started it.
    """
    global _server_started, _server_generation
    with _server_lock:
        if _server_started:
            return False
        _server_started = True
        _server_generation += 1
        generation = _server_generation

    def run():
        global _server_started
        try:
            serve(port, generation=generation)
        except Exception as e:
            with _server_lock:
                if generation == _server_generation:
                    _server_started = False
            try:
                from applog import get_logger
                get_logger().warning("page_server could not start on port %s: %s", port, e)
            except Exception:
                pass

    threading.Thread(target=run, daemon=True, name="page-server").start()
    # A moment to let a port conflict surface, so Settings can report it
    # rather than claiming a server that immediately died is running.
    time.sleep(0.05)
    return True


# The text readers a page loads stay cached in the app for its whole life (several GB of RAM
# and GPU memory) unless something frees them. The bridge frees them once no page has been read
# for this long; the next page loads them again, a few seconds slower. The detector and the
# eraser are given back sooner on their own (vram.COMIC_GPU_IDLE_SECONDS).
IDLE_RELEASE_SECONDS = 600.0
# How soon to look again when a page or a Scanlate job holds the pipeline lock at release time.
_IDLE_RETRY_SECONDS = 60.0
_idle_lock = threading.Lock()
_last_read = 0.0
_idle_timer = None


def _detect_and_ocr_page(*args, **kwargs):
    """scanlate.detect_and_ocr_page, after which the readers it loaded are freed once idle,
    even when the read failed."""
    from scanlate import scanlate
    try:
        return scanlate.detect_and_ocr_page(*args, **kwargs)
    finally:
        _note_read_done()


def _note_read_done() -> None:
    """A page's read just ended: the readers are freed IDLE_RELEASE_SECONDS after the last one."""
    global _last_read, _idle_timer
    with _idle_lock:
        _last_read = time.monotonic()
        if _idle_timer is None:
            _idle_timer = _start_idle_timer(IDLE_RELEASE_SECONDS)


def _start_idle_timer(seconds: float):
    timer = threading.Timer(seconds, _idle_check)
    timer.daemon = True
    timer.name = "page-server-idle-release"
    timer.start()
    return timer


def _idle_check() -> None:
    global _idle_timer
    with _idle_lock:
        wait = IDLE_RELEASE_SECONDS - (time.monotonic() - _last_read)
        if wait > 0:
            _idle_timer = _start_idle_timer(wait)
            return
    # Under the pipeline lock, so no page or Scanlate job is reading while the readers go.
    if not PIPELINE_LOCK.acquire(blocking=False):
        with _idle_lock:
            _idle_timer = _start_idle_timer(_IDLE_RETRY_SECONDS)
        return
    try:
        with _idle_lock:
            wait = IDLE_RELEASE_SECONDS - (time.monotonic() - _last_read)
            _idle_timer = _start_idle_timer(wait) if wait > 0 else None
        if wait <= 0:
            _release_readers()
    finally:
        PIPELINE_LOCK.release()


def _release_readers() -> None:
    from applog import get_logger
    try:
        from image_ocr import ocr
        # The text reader's helper processes end on their own once idle.
        ocr.release_models(keep_text_reader=True)
        get_logger().info("Extension bridge: freed the text readers after %d minutes with no page",
                          IDLE_RELEASE_SECONDS // 60)
    except Exception as e:
        get_logger().warning("Extension bridge: the text readers were not freed (%s)", type(e).__name__)


def cancel_idle_release() -> None:
    """Stops a pending release (tests, so no timer outlives its test)."""
    global _idle_timer
    with _idle_lock:
        if _idle_timer is not None:
            _idle_timer.cancel()
        _idle_timer = None


def stop_server() -> bool:
    """Stops the endpoint if it's running (the app's clean shutdown,
    services/shutdown_service.py, and turning the bridge off). Call it from
    any thread but the server's own: shutdown() waits for serve_forever()
    to return. True if it stopped one."""
    global _server, _server_started, _server_generation
    with _server_lock:
        server, _server = _server, None
        _server_started = False
        _server_generation += 1
    if server is None:
        return False
    server.shutdown()
    server.server_close()
    return True


def server_running() -> bool:
    with _server_lock:
        return _server_started
