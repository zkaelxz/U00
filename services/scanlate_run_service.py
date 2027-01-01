"""
services/scanlate_run_service.py -- the automatic Scanlate run for the API: detect text
regions, OCR them, translate them and render the typeset page, one page at
a time, as ONE background job per drama (`scanlate_<drama_id>`).

Modes (user decision 2026-09-29):
- "missing" ("Translate all pages"): pages that already have regions are
  skipped (their typeset image is rendered if it is missing);
- "page" ("Redo this page"): that page's regions are replaced;
- "all" ("Redo all"): every page's regions are replaced; needs confirm.

Safety (spec §4):
- Translation is id-keyed (scanlate_translate.translate_regions_by_id): a short,
  reordered, padded or unparseable answer applies nothing to that page;
  its OCR text is still saved and a note says so.
- A page's regions are replaced only if its region ids and rev are still
  what the job read before detecting (db.replace_bubbles_if_unchanged), so
  a page edited while the job ran keeps the edit; the job notes it.
- A redo never trades a page's translated regions for nothing (no region
  detected), for OCR-only text (translation failed), or for an incomplete
  result (OCR lost some regions, or a chunk of a dense page was rejected so
  some regions stayed untranslated): the old regions are kept and the page's
  notes say so. Hand-corrected source text is kept the same way when a redo's
  OCR fails on some regions.
- Rolling context comes from the predecessor page's stored
  context_summary; each page stores its own afterwards.
- SFX regions are not sent to the engine (region_excluded_from_auto).
- Cancel is checked between pages. Spend is logged with db.log_usage
  ("scanlate_translate"); there is no spend cap (user decision Q4).
- Keys, the HF token, the OCR backend and the Tesseract program come from
  the saved settings on the server, never from the request.
- Every note is redacted and path-stripped before it is stored.
Model runs hold the pipeline lock shared with the extension bridge.
No FastAPI import.
"""
import contextlib
import contextvars
import importlib.util
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import background_jobs
import db
from scanlate.ko_name_memory import KoreanNameMemory
from scanlate import scanlate_cast
from translate import word_replacements
from engine_backends.redaction import redact_secrets
from engine_backends import engine_registry
from engine_backends import shared as engine_shared
from engine_backends import llm_tasks, paid_calls, translate_pipeline
from engine_backends import local as engine_local
from engine_backends.run_limits import TranslateRunStopped
from engine_backends.vision import VISION_ENGINES
from engine_backends.shared import LLMTaskTimeout, TranslationCancelled
from lib import cancellable_lock
from lib.atomic_write import atomic_write
from memory_headroom import HeadroomError
import job_timing
from comic import page_import_limits
from services import (cast_picture_service, comic_chapters_service, comic_fixes_service, comic_glossary_service,
                      image_text_service)
from services import scanlate_pages_service as pages_svc
from services import scanlate_render_service as render_svc
from services import ownership_service, paid_job_service, settings_service, translate_service
from lib.errors import (
    ConflictError,
    DependencyUnavailableError,
    InvalidInputError,
    MissingKeyError,
    UnsupportedOperationError,
)

log = logging.getLogger(__name__)

_OCR_ERRORED = "OCR failed on this page, so nothing was saved. Check the OCR backend in Diagnostics."
_OCR_NO_TEXT = ("OCR found no text on this page, so nothing was saved. If the page has no lettering "
                "this is expected; if it does, check the OCR backend and redo it.")


class _DetectSkipped(Exception):
    """A read-ahead detection that was not started because the page before it failed."""


class OcrReadFailed(Exception):
    """A page whose OCR produced no text. Its message is fixed text, so the
    job's failure note carries no path or exception detail."""


MODES = ("missing", "page", "pages", "all")
_CONFIRM_PAGES = ("Redo replaces the text regions of the selected pages, including any you "
                  "edited. Confirm to continue.")
_CONFIRM_ALL = ("Redo all replaces the text regions of every page, including any you "
                "edited. Confirm to continue.")


def _build_engine(engine_name: str):
    if engine_name not in engine_registry.ENGINES:
        raise InvalidInputError(engine_registry.unknown_engine_message(engine_name))
    api_key = translate_service.resolve_api_key(engine_name)
    if api_key is None:
        raise MissingKeyError(engine_name)
    try:
        return engine_registry.get_engine(
            engine_name, api_key,
            free_tier=engine_name == "gemini" and bool(settings_service.get("gemini_free_tier")),
            base_url=settings_service.ollama_url()
            if engine_name == "ollama" else None)
    except Exception:
        raise DependencyUnavailableError(
            f"The {engine_name} engine could not be started on this PC.") from None


def _require_ocr_backend(drama_id: int) -> None:
    """detect_and_ocr_page reports an OCR failure per page, so a backend that
    can't run is refused here, naming what is missing."""
    from image_ocr import ocr
    lang = pages_svc.require_drama(drama_id).get("source_language") or "zh"
    ocr.require_backend(settings_service.resolve_ocr_backend(lang),
                        str(settings_service.get("tesseract_cmd")) or None)


def _require_paddle() -> None:
    """Captions on the art are read by the page's own line reader (RapidOCR); PaddleOCR is
    the fallback, needed only when that reader cannot read lines (Korean, a manga-ocr page)."""
    from image_ocr import ocr
    ocr.require_backend("paddle", None)


def _require_opencv() -> None:
    """scanlate imports cv2 lazily inside detection and rendering, so without
    it every page would fail and the job would still end "done"."""
    if importlib.util.find_spec("cv2") is None:
        raise DependencyUnavailableError(
            "Scanlate needs opencv-python. Install it in Diagnostics.",
            details={"reason": "missing_package", "package": "opencv-python"})


# Small on purpose: a reader who stops after a page should not have paid for a whole chapter.
READ_AHEAD_PAGES = 3


def start_run(drama_id: int, mode: str = "missing", page_id: int | None = None, confirm: bool = False,
              engine: str | None = None, detect_backend: str = "auto",
              chapter_id: str | None = None, art_captions: bool = False,
              read_ahead_from: int | None = None, page_ids: list | None = None,
              keep_text: bool = False, engine_swapped: bool = False) -> dict:
    """Starts the drama's Scanlate run. 409: a job or import is running,
    or mode "all" without confirm. 503: no key for the engine. 400: no
    pages. `chapter_id` limits "missing"/"all" to one chapter. `art_captions` also
    translates the large text drawn on the art (needs RapidOCR or PaddleOCR). `read_ahead_from` is the page
    a reader is on: the run covers it and the READ_AHEAD_PAGES visible pages after it ("missing" skips the translated ones), and (nobody
    having asked for this spend) is refused for a capped engine while no monthly cap is set.
    Mode "pages" redoes the pages in `page_ids` (confirm required, like "all"). `keep_text` (modes
    page, pages, all) skips detection and OCR: the text already read is translated again and
    the pages are typeset again; a page with no text read yet is read normally. `engine_swapped`:
    Ollama stands in for a default the account may not use (api.auth.engine_for_caller).
    Returns {job_id, engine, mode}."""
    pages_svc.require_drama(drama_id)
    if mode not in MODES:
        raise InvalidInputError("mode must be 'missing', 'page', 'pages' or 'all'.")
    if keep_text and mode == "missing":
        raise InvalidInputError("keep_text only works when redoing pages.")
    if (mode == "pages") != (page_ids is not None):
        raise InvalidInputError("page_ids is required for mode 'pages' and used only there.")
    if detect_backend not in pages_svc.DETECT_BACKENDS:
        raise InvalidInputError("detect_backend must be 'auto', 'cv' or 'ml'.")
    pages = db.list_pages(drama_id)
    if not pages:
        raise UnsupportedOperationError("This title has no pages yet. Upload some first.")
    if mode == "page":
        if page_id is None:
            raise InvalidInputError("page_id is required to redo one page.")
        pages_svc.require_page(drama_id, page_id)
    elif page_id is not None:
        raise InvalidInputError("page_id is only used to redo one page.")
    if chapter_id is not None and mode == "page":
        raise InvalidInputError("chapter_id can't be combined with a single page.")
    if mode == "all" and not confirm:
        raise ConflictError(_CONFIRM_ALL)
    if mode == "pages":
        if not page_ids:
            raise InvalidInputError("Pick at least one page to redo.")
        owned = {p["id"] for p in pages}
        if any(pid not in owned for pid in page_ids):
            raise InvalidInputError("Some of those pages are not in this title.")
        if not confirm:
            raise ConflictError(_CONFIRM_PAGES)
    if read_ahead_from is not None and (mode != "missing" or chapter_id is not None):
        raise InvalidInputError("read_ahead_from only works with mode 'missing' and no chapter.")
    # Pages marked "not part of the story" are skipped, and a chapter limits the run.
    if mode == "pages":
        # Reading order, and hidden pages stay out of the story; a cover the person picked by hand is run.
        wanted = set(page_ids or [])
        targets = [pid for pid in comic_chapters_service.run_page_ids(drama_id, with_covers=True) if pid in wanted]
    else:
        targets = ([page_id] if mode == "page"
                   else comic_chapters_service.run_page_ids(drama_id, chapter_id))
    if read_ahead_from is not None:
        if read_ahead_from not in targets:
            raise UnsupportedOperationError("That page is not in the reading order.")
        start = targets.index(read_ahead_from)
        targets = [pid for pid in targets[start:start + 1 + READ_AHEAD_PAGES]
                   if _missing_run_has_work(drama_id, pid)]
        if not targets:
            # A job that would find nothing to do still holds the title's one job id,
            # so the person's own action on the title would be refused meanwhile.
            raise UnsupportedOperationError("The pages ahead have nothing left to translate or typeset.",
                                            details={"reason": "NOTHING_TO_READ_AHEAD"})
    if not targets:
        raise UnsupportedOperationError("No pages to run: they are all hidden.")
    job_mode = mode
    if mode != "missing" and not ownership_service.acting_may_edit_lines():
        if any(pid is not None and db.load_bubbles(pid) for pid in targets):
            # Redoing a page rewrites its text boxes, hand edits included: an edit, as for a box redo.
            ownership_service.require_acting_lines_edit()
        # The pages are empty now, but someone may add boxes before the run reaches them: the run then
        # leaves those pages alone, as "Translate missing" does, instead of replacing someone's edit.
        job_mode = "missing"
    _require_opencv()
    _require_ocr_backend(drama_id)
    if art_captions:
        lang = pages_svc.require_drama(drama_id).get("source_language") or "zh"
        if pages_svc.art_caption_reader(lang, settings_service.resolve_ocr_backend(lang)) is None:
            _require_paddle()
    engine_name = engine or str(settings_service.get("default_engine"))
    if read_ahead_from is not None:
        paid_job_service.require_cap_for_unattended(
            engine_name, bool(settings_service.get("gemini_free_tier")),
            # A swapped-in Ollama runs its default, which may be hosted and billed per token, and the
            # member did not choose it. Elsewhere None keeps the pre-existing check of the local default.
            engine_registry.effective_default_model(engine_name) if engine_swapped else None)
    # Pure-MT engines are called once per region, outside call_llm_json.
    built = llm_tasks.bound_batches(_build_engine(engine_name))
    started = pages_svc.start_drama_job(
        drama_id, _run_job, pages_svc.job_id(drama_id), drama_id, job_mode, targets,
        engine_name, built, detect_backend, art_captions, keep_text,
        description=f"Scanlate translate (title {drama_id})")
    return {**started, "engine": engine_name, "mode": mode}


def _missing_run_has_work(drama_id: int, page_id) -> bool:
    """Whether a "missing" run would do anything on this page (_detect_stage's
    rule): read a page with no text yet, or typeset one that has none and
    has something to place."""
    page = db.get_page(page_id, drama_id=drama_id)
    if page is None:
        return False
    bubbles = db.load_bubbles(page_id)
    if not any(_has_text(b) for b in bubbles) or _read_but_untranslated(bubbles, page):
        return True
    return not page.get("rendered_filename") and render_svc.has_something_to_place(bubbles)


def _is_sent_for_translation(region: dict, gloss_sfx: bool) -> bool:
    """Whether _translate asks for this region's English. A skipped region (an
    effect, stamp or already-English text) and a sound effect left to the art
    are deliberately left in their own language; a locked region keeps the English it has."""
    from scanlate import scanlate_regions
    return bool(not region.get("skip") and not region.get("locked")
                and (gloss_sfx or not scanlate_regions.region_excluded_from_auto(region))
                and (region.get("source_text") or "").strip())


_BLANK_ANSWER = "came back with an empty translation"


def _read_but_untranslated(regions: list, page: dict) -> bool:
    """A page OCR read but whose translation failed: regions are meant to be
    translated and none has English. A page with some English is left alone,
    since its regions may be hand-typed and a missing run must not redo them.
    A page the engine answered blank is not asked again: it would answer
    blank, and be paid for, on every run."""
    if any(_BLANK_ANSWER in n.get("message", "") for n in pages_svc.parse_notes(page.get("run_notes"))):
        return False
    gloss_sfx = bool(settings_service.get("scanlate_sfx_gloss"))
    wanted = [b for b in regions if _is_sent_for_translation(b, gloss_sfx)]
    return bool(wanted) and not any((b.get("translated_text") or "").strip() for b in wanted)


def _has_text(region: dict) -> bool:
    return bool((region.get("source_text") or "").strip()
                or (region.get("translated_text") or "").strip())


def _predecessor_page(drama_id: int, page_id: int):
    """The page before this one in the run's order. Hidden pages are not part
    of the story, so they are stepped over; a page that is itself hidden (a
    single-page redo) falls back to the full order."""
    visible = {p["id"] for p in db.list_pages(drama_id)} & set(
        comic_chapters_service.run_page_ids(drama_id))
    prev = None
    for p in db.list_pages(drama_id):
        if p["id"] == page_id:
            break
        if page_id not in visible or p["id"] in visible:
            prev = p
    return prev


def _predecessor_context(drama_id: int, page_id: int) -> str:
    """The stored context of the page before this one in the run's order."""
    return (_predecessor_page(drama_id, page_id) or {}).get("context_summary") or ""


_TAIL_REGIONS = 3


def _predecessor_tail(drama_id: int, page_id: int) -> str:
    """The last translated lines of the previous page, source beside English.
    A webtoon sentence often runs across a page break, and the one-sentence
    summary alone leaves the next page's opening fragment with nothing to
    attach to."""
    prev = _predecessor_page(drama_id, page_id)
    if prev is None:
        return ""
    lines = [f"{(b.get('source_text') or '').strip()} => {(b.get('translated_text') or '').strip()}"
             for b in db.load_bubbles(prev["id"])
             if (b.get("translated_text") or "").strip() and not b.get("skip")]
    if not lines:
        return ""
    return ("Last lines of the previous page (source => English); the first lines of this page "
            "may continue the same sentence: " + " | ".join(lines[-_TAIL_REGIONS:]))


def _translation_context(drama_id: int, page_id: int) -> str:
    return " ".join(part for part in (_predecessor_context(drama_id, page_id),
                                       _predecessor_tail(drama_id, page_id)) if part)


# Enough of a translated page to show how its names and club or place terms were put.
_STORED_LINES = 12


def _side_by_side_context(summary: str, stored_page_id, previous_regions: list) -> str:
    """The context of a page translated while the page before it still is: the newest
    summary this run has, the English of the newest page it stored (in the blind test of
    2026-11-26, pages without it romanised a club name an earlier page had put in English),
    and the previous page's last lines as read, with no English yet."""
    stored = [f"{(b.get('source_text') or '').strip()} => {(b.get('translated_text') or '').strip()}"
              for b in (db.load_bubbles(stored_page_id) if stored_page_id is not None else [])
              if (b.get("translated_text") or "").strip() and not b.get("skip")]
    earlier = ("Lines of an earlier page of this chapter (source => English); put the same names "
               "and terms the same way: " + " | ".join(stored[-_STORED_LINES:])) if stored else ""
    lines = [(b.get("source_text") or "").strip() for b in previous_regions
             if not b.get("skip") and b.get("kind") != "sfx" and (b.get("source_text") or "").strip()]
    tail = ("Last lines of the previous page (source only; it is being translated at the same "
            "time, so its English isn't ready); the first lines of this page may continue the "
            "same sentence: " + " | ".join(lines[-_TAIL_REGIONS:])) if lines else ""
    return " ".join(part for part in (summary, earlier, tail) if part)


_STAMP_LOOKBACK_PAGES = 4

_WAITING_NOTE = "Waiting for another comic job to finish with the OCR and detector models"


def _detector_note(detect_backend: str, notes: list) -> tuple:
    from scanlate import scanlate_detect, scanlate_koharu
    if detect_backend == "koharu":
        if not any(scanlate_koharu.FALLBACK_SENTENCE in str(n[-1]) for n in notes):
            return ("info", "Detector: Koharu high-res (experimental).")
        detect_backend = "auto"
    fell_back = any(scanlate_detect.ML_FALLBACK_SENTENCE in str(n[-1]) for n in notes)
    if detect_backend == "cv" or fell_back:
        why = " (the ML detector could not run)" if fell_back else ""
        return ("info", f"Detector: OpenCV heuristic{why}.")
    if detect_backend == "ml" or scanlate_detect.bubble_ml_weights_cached():
        return ("info", "Detector: ML model.")
    return ("warning", scanlate_detect.ML_MISSING_NOTE)


def load_translation_guide(drama: dict) -> tuple:
    """(glossary terms, character notes) for a title's comic translations: the series glossary,
    and the series cast's names, pronouns and voice notes (scanlate_cast, which also says whose
    word wins). A title with no series has no cast."""
    series_id = (drama or {}).get("series_id")
    terms = db.list_run_glossary_terms(drama or {})
    if not series_id:
        return (terms or None), ""
    return terms, scanlate_cast.character_notes(db.list_series_characters(series_id), terms)


_TITLE_MEMORY_FILE = "title_memory.json"
# Far above what the capped names and cast take; a bigger file was not written by a run.
_TITLE_MEMORY_MAX_BYTES = 1_000_000


class _TitleMemory:
    """The names and he/she a title's earlier runs settled, kept in the title's folder so the
    next chapter spells them the same without anyone adding glossary entries. Pages translated
    side by side learn into it from several threads, hence the lock."""

    def __init__(self):
        self._lock = threading.Lock()
        self.names: dict = {}
        self.cast: dict = {}
        # The series' cast sheet: what a person set there goes before what pages learned.
        self.series_cast: list = []

    @staticmethod
    def _path(drama_id: int) -> str:
        return os.path.join(db.drama_dir(drama_id), _TITLE_MEMORY_FILE)

    @classmethod
    def load(cls, drama_id: int) -> "_TitleMemory":
        from scanlate import scanlate_translate
        memory = cls()
        series_id = (db.get_drama(drama_id) or {}).get("series_id")
        if series_id:
            memory.series_cast = db.list_series_characters(series_id)
        # A missing or damaged file starts the title afresh: the memory only saves wording
        # work and must never stop a run.
        try:
            path = cls._path(drama_id)
            if os.path.getsize(path) <= _TITLE_MEMORY_MAX_BYTES:
                with open(path, encoding="utf-8") as fh:
                    memory.names, memory.cast = scanlate_translate.clean_title_memory(json.load(fh))
        except (OSError, ValueError, RecursionError):
            pass
        return memory

    def prompt_block(self, glossary) -> str:
        """The names and pronouns section of the translation prompt, without what the glossary or
        the cast sheet settles; adding an entry to either is how a wrong learned one is fixed."""
        from scanlate import scanlate_translate
        with self._lock:
            return scanlate_translate.learned_block(self.names, self.cast, glossary, self.series_cast)

    def learn(self, found: dict, source_texts, english_texts) -> None:
        from scanlate import scanlate_translate
        with self._lock:
            scanlate_translate.keep_learned(found, self.names, self.cast,
                                            list(source_texts), list(english_texts))

    def save(self, drama_id: int) -> None:
        with self._lock:
            data = json.dumps({"names": self.names, "cast": self.cast}, ensure_ascii=False)
        try:
            atomic_write(self._path(drama_id), data)
        except OSError:
            pass

    @contextlib.contextmanager
    def saving(self, drama_id: int):
        """Saves on the way out however the run ends, so a cancelled run keeps what its
        earlier pages learned."""
        try:
            yield self
        finally:
            self.save(drama_id)


def _page_image(drama_id: int, page_id: int, engine_name: str, model=None):
    """(bytes, mime, scale) of the page as it is sent with its regions, or None
    when the setting is off, nothing can read the picture (picture_readers),
    or the file can't be
    prepared; the page is then translated from its text alone. `scale` maps a
    region's box from the stored page to the sent picture, which is cut down
    to the provider's size limit."""
    if not settings_service.get("scanlate_page_image") or not (
            engine_name in VISION_ENGINES or _sends_text_off_pc(engine_name, model)):
        return None
    try:
        page = db.get_page(page_id, drama_id=drama_id) or {}
        with open(render_svc.original_path(drama_id, page), "rb") as handle:
            content = handle.read()
    except Exception:
        return None
    # Read the stored value, not the "zh" fallback used elsewhere: an unset language must
    # send PNG, the safe format.
    return page_picture(content, (db.get_drama(drama_id) or {}).get("source_language"))


def page_picture(content: bytes, source_language=None):
    """_page_image's (bytes, mime, scale) for a page already in memory, or None
    when it can't be prepared. The caller has checked the setting and the engine."""
    try:
        _fmt, width, _height = page_import_limits.check_image(content)
        data, mime, sent_width, _sent_height = image_text_service.prepare_picture(
            content, source_language)
    except Exception:
        return None
    return data, mime, sent_width / width


# The owner's blind test of six models on 10 text-heavy pages (2026-11-22): Gemma 4
# 31B on Ollama's servers was best on the most pages at under half of Haiku's cost.
PAGE_IMAGE_OLLAMA_MODEL = "gemma4:31b-cloud"
# Measured on 16 comic pages: with the picture, Haiku 5.5 reads dialogue as well
# as Sonnet 5.5 at about a fifteenth of the cost.
PAGE_IMAGE_CLAUDE_MODEL = "claude-haiku-5-5"
# Once Ollama can't serve Gemma (not running, not signed in), it is skipped
# this long, so a run doesn't wait on a failing request for every page.
OLLAMA_READER_RETRY_SECONDS = 600
_ollama_reader_down_until = 0.0
# Named, not "every engine but Ollama": a local engine added later (or the test
# engine) must not start sending pages to Ollama's servers.
_CLOUD_ENGINES = frozenset({"claude", "gemini", "openai", "deepseek"})


def _sends_text_off_pc(engine_name: str, model) -> bool:
    """Whether the chosen engine already sends the page off this PC. Only then is
    Gemma on Ollama's servers offered the picture: a local Ollama model never
    starts sending pages away (the rule OLLAMA_CLOUD_MODELS keeps)."""
    if engine_name == "ollama":
        return engine_local.is_ollama_cloud_model(model)
    return engine_name in _CLOUD_ENGINES


def _ollama_picture_reader(engine, engine_name: str):
    """Gemma on Ollama's servers as a picture reader, or None when the chosen
    engine stays on this PC, already is Gemma, Ollama recently failed, or the
    PC's Ollama isn't answering. A member's own Ollama key goes to ollama.com
    directly, so the PC's Ollama need not answer then."""
    global _ollama_reader_down_until
    model = getattr(engine, "model", None)
    if model == PAGE_IMAGE_OLLAMA_MODEL or not _sends_text_off_pc(engine_name, model):
        return None
    try:
        if engine_local.member_cloud_key() is None:
            if time.monotonic() < _ollama_reader_down_until:
                return None
            if not engine_local.check_ollama_reachable(settings_service.ollama_url()):
                # The check's own cache is seconds long, and an Ollama address that is
                # switched off costs its whole timeout on every page.
                _ollama_reader_down_until = time.monotonic() + OLLAMA_READER_RETRY_SECONDS
                return None
        return llm_tasks.bound_batches(engine_registry.get_engine(
            "ollama", translate_service.resolve_api_key("ollama"), model=PAGE_IMAGE_OLLAMA_MODEL,
            base_url=settings_service.ollama_url()))
    except Exception:
        return None


def _note_ollama_reader_failed(exc) -> None:
    """Skips Gemma for a while after Ollama said it can't serve it. A member's
    refused key is that member's problem, so it doesn't stop it for others."""
    global _ollama_reader_down_until
    if (isinstance(exc, (engine_local.OllamaUnavailableError, engine_local.OllamaCloudLimitError,
                         LLMTaskTimeout))
            and engine_local.member_cloud_key() is None):
        _ollama_reader_down_until = time.monotonic() + OLLAMA_READER_RETRY_SECONDS


def _picture_engine(engine, engine_name: str):
    """The chosen engine as a picture reader: Claude is swapped for Haiku 5.5
    here only, so text-only translation keeps the model the user picked. Any
    other engine, or a Haiku that can't be built, is used as chosen."""
    if engine_name != "claude" or getattr(engine, "model", None) == PAGE_IMAGE_CLAUDE_MODEL:
        return engine
    try:
        return llm_tasks.bound_batches(engine_registry.get_engine(
            "claude", translate_service.resolve_api_key("claude"), model=PAGE_IMAGE_CLAUDE_MODEL))
    except Exception:
        return engine


def picture_readers(engine, engine_name: str) -> list:
    """[(engine, engine name)] to read a page's picture with, tried in order
    until one answers: Gemma on Ollama's servers, then the chosen engine (Haiku
    for Claude) when it takes pictures. Empty: the page goes as text alone."""
    readers = []
    gemma = _ollama_picture_reader(engine, engine_name)
    if gemma is not None:
        readers.append((gemma, "ollama"))
    if engine_name in VISION_ENGINES:
        readers.append((_picture_engine(engine, engine_name), engine_name))
    return readers


def _translate_with_image(by_key: dict, page_image, engine, drama: dict, context: str, usage_cb,
                          glossary, character_notes: str, chapter_brief: str, notes: list,
                          then: str = "it was translated from its text alone",
                          names_out: dict | None = None, cast_pictures=()):
    """(result, new_context) of the page-with-image request, or (None, context)
    after a note (ending with `then`, what the caller does next) when it failed
    or its answer could not be matched by id. `cast_pictures` go with it
    (cast_picture_service.for_page)."""
    from scanlate import scanlate_translate
    data, mime, scale = page_image
    regions = [{"id": key, "text": b["source_text"],
                "box": {name: round(b[name] * scale) for name in ("x", "y", "w", "h")}, "kind": b.get("kind")}
               for key, b in by_key.items()]
    gemma = getattr(engine, "model", None) == PAGE_IMAGE_OLLAMA_MODEL
    result, new_context = None, context
    try:
        # A chunk whose answer is unusable is left out; the caller's retry asks for its regions.
        for chunk, chunk_notes in scanlate_translate.picture_chunks(regions, character_notes):
            part, chunk_context = scanlate_translate.translate_regions_with_image(
                chunk, data, mime, engine, drama, previous_context=new_context, usage_cb=usage_cb,
                glossary_terms=glossary, character_notes=chunk_notes, chapter_brief=chapter_brief,
                names_out=names_out, cast_pictures=cast_pictures)
            if part is not None:
                result, new_context = {**(result or {}), **part}, chunk_context
        return result, new_context
    except (HeadroomError, TranslateRunStopped):
        raise
    except LLMTaskTimeout:
        # Gemma runs on Ollama's servers, so its slow request holds nothing the
        # next reader needs; the run's own engine timing out stops the run.
        if not gemma:
            raise
        _note_ollama_reader_failed(LLMTaskTimeout())
        notes.append(("info", f"Reading this page's picture with {PAGE_IMAGE_OLLAMA_MODEL} timed "
                              f"out; {then}."))
        return None, context
    except Exception as exc:
        if gemma:
            _note_ollama_reader_failed(exc)
        reason = f"{type(exc).__name__}: {engine_shared.redact_secrets(str(exc))}"
        model = getattr(engine, "model", None) or "the chosen engine"
        notes.append(("info", f"Reading this page's picture with {model} failed ({reason}); {then}."))
        return None, context


def _translate_with_readers(by_key: dict, page_image, engine, engine_name: str, drama: dict,
                            context: str, drama_id: int, glossary, character_notes: str,
                            chapter_brief: str, notes: list, names_out: dict | None):
    """_translate_with_image through each engine that can read the picture, in order, until
    one gives an answer: (result, new_context), or (None, context) when none did."""
    result, new_context = None, context
    readers = picture_readers(engine, engine_name)
    for i, (reader, reader_name) in enumerate(readers):
        later = readers[i + 1][0] if i + 1 < len(readers) else None
        result, new_context = _translate_with_image(
            by_key, page_image, reader, drama, context,
            paid_calls.usage_logger(drama_id, reader_name, reader, "scanlate_translate"),
            glossary, character_notes, chapter_brief, notes, names_out=names_out,
            cast_pictures=cast_picture_service.for_page(
                drama, glossary, reader, reader_name, [b["source_text"] for b in by_key.values()],
                nearby=context, notes=notes),
            then=(f"trying {getattr(later, 'model', None) or 'the chosen engine'} next"
                  if later is not None else "it was translated from its text alone"))
        if result is not None:
            break
    return result, new_context


def _translate(bubbles: list, engine, engine_name: str, drama: dict, glossary, context: str,
               drama_id: int, notes: list, character_notes: str = "", chapter_brief: str = "",
               page_image=None, memory: "_TitleMemory | None" = None):
    """Translates the eligible regions in place. Each region is sent under
    an explicit key and its answer is applied through a key -> region map
    built here, never by the position of the answer. Returns (ok, context):
    ok is False when a translation was wanted but not applied (the notes
    say why); context is the new rolling context, or None if none.
    `page_image` is _page_image's result: the page is then sent with its
    regions, and the text-only request below is the fallback when that fails.
    `memory` adds the title's learned names and pronouns to the prompt and learns what
    the answer reports."""
    from scanlate import scanlate_translate
    # A sound effect is translated only to be glossed beside the art, so it is
    # asked for only when the person turned that on.
    gloss_sfx = bool(settings_service.get("scanlate_sfx_gloss"))
    by_key = {str(i): b for i, b in enumerate(bubbles) if _is_sent_for_translation(b, gloss_sfx)}
    if not by_key:
        return True, None
    keyed = {key: b["source_text"] for key, b in by_key.items()}
    character_notes = comic_glossary_service.with_reference(
        character_notes, (drama or {}).get("source_language") or "zh", list(by_key.values()),
        glossary)
    character_notes = comic_fixes_service.with_fixes(character_notes, drama, list(by_key.values()))
    found = {}
    if memory is not None:
        character_notes = "\n\n".join(p for p in (character_notes, memory.prompt_block(glossary)) if p)

    # What the text request and every retry of it are told besides the text.
    told: dict[str, Any] = {
        "previous_context": context, "glossary_terms": glossary, "character_notes": character_notes,
        "chapter_brief": chapter_brief, "kinds_by_id": {key: b.get("kind") for key, b in by_key.items()},
        "usage_cb": paid_calls.usage_logger(drama_id, engine_name, engine, "scanlate_translate")}

    result, new_context = None, context
    if page_image is not None:
        result, new_context = _translate_with_readers(
            by_key, page_image, engine, engine_name, drama, context, drama_id, glossary,
            character_notes, chapter_brief, notes, found if memory is not None else None)
    try:
        if result is None:
            result, new_context = scanlate_translate.translate_regions_by_id(
                keyed, engine, drama, names_out=found if memory is not None else None, **told)
    except (HeadroomError, LLMTaskTimeout, TranslateRunStopped):
        # The Ollama check refuses on every page, and a timed-out request is
        # still running and would refuse the next page's call: stop the job once.
        raise
    except Exception as exc:
        notes.append(("warning", f"Translation failed ({type(exc).__name__}: {exc}). The OCR "
                                 "text was saved; use Redo this page to try again."))
        return False, None
    if result is None:
        result = scanlate_translate.retry_missing_regions(keyed, {}, engine, drama, **told) or None
        new_context = context
    if result is None:
        notes.append(("warning", "The translation answer could not be matched to this page's "
                                 "regions, so none of it was applied. The OCR text was saved; "
                                 "use Redo this page to try again."))
        return False, None
    if len(result) < len(by_key):
        result = scanlate_translate.retry_missing_regions(keyed, result, engine, drama, **told)
    result, leaking = scanlate_translate.recheck_source_script(keyed, result, engine, drama, **told)
    if leaking:
        notes.append(("warning", f"{len(leaking)} of {len(by_key)} regions still contain "
                                 "Japanese, Chinese or Korean characters after a second try. "
                                 "Fix them in the Review screen or use Redo this page."))
    unusable = set(scanlate_translate.unusable_answers(keyed, result))
    if unusable:
        notes.append(("warning", f"{len(unusable)} of {len(by_key)} regions {_BLANK_ANSWER}, "
                                 "an echo of the original text, not words, or one phrase repeated over and over, "
                                 "and were left as drawn. Type the English in the Review screen or use Redo this page."))
    if memory is not None and found:
        # An echoed or non-word answer is not kept as the page's English, so it must not vouch
        # for a character's name either.
        memory.learn(found, keyed.values(), [t for k, t in result.items() if k not in unusable])
    for key, text in result.items():
        by_key[key]["translated_text"] = "" if key in unusable else text
    # The picture request is told to answer "" for a watermark; a model can also do
    # that for a real balloon, and the page would then show the original with no
    # sign that anything went wrong.
    blank = sum(1 for key in result if key not in unusable and not (result[key] or "").strip())
    if blank:
        notes.append(("warning", f"{blank} of {len(by_key)} regions {_BLANK_ANSWER} "
                                 "and were left as they are. If one is real "
                                 "dialogue, type it in the Review screen or use Redo this page."))
    if len(result) < len(by_key):
        # A rejected chunk of a dense page is simply absent from the result.
        # What was translated is kept on the regions (a first run saves it); the
        # False return is what stops a redo from replacing a complete page.
        notes.append(("warning", f"{len(by_key) - len(result)} of {len(by_key)} regions weren't "
                                 "translated: part of the answer couldn't be matched to them "
                                 "by id. Use Redo this page to try again."))
        return False, new_context
    return True, new_context


def _swap_words(drama: dict, regions: list) -> None:
    """Applies the series' word replacements to the English of `regions`, which the caller
    limits to what this run just wrote. They are applied here, not inside the translation
    call, because the series is known only to the service and that call is shared with
    Quick read, whose titles have none."""
    replace = word_replacements.replacer_for(drama)
    if replace is not None:
        for region in regions:
            region["translated_text"] = replace(region.get("translated_text") or "")


def _translated_since(bubbles: list, english_before: list) -> list:
    """The regions whose English differs from `english_before` (their English when the
    translation call began), i.e. the ones that call translated."""
    return [b for b, before in zip(bubbles, english_before) if b.get("translated_text") != before]


def _condense_signs(drama_id: int, page_id: int, bubbles: list, engine, engine_name: str,
                    drama: dict, notes: list, page_bubbles: list | None = None) -> None:
    """Shortens the English of a sign that would be set below the readable size, and of a speech
    balloon that cannot hold it. A page whose picture can't be read, or an answer that can't be
    used, leaves the full translation as it was; only the stop signals the run lets through are
    raised."""
    from scanlate import scanlate_condense
    from scanlate import scanlate_page_decode
    from scanlate import scanlate_render
    from core import LANGUAGE_NAMES
    if not any(b.get("kind") in ("sign", "bubble", None) and b.get("translated_text") for b in bubbles):
        return
    source = LANGUAGE_NAMES.get((drama or {}).get("source_language") or "zh", "source-language")
    usage = paid_calls.usage_logger(drama_id, engine_name, engine, "scanlate_translate")
    stops = (HeadroomError, LLMTaskTimeout, TranslateRunStopped, TranslationCancelled,
             background_jobs.JobCancelled)
    changed, balloons = [], []
    try:
        path = render_svc.original_path(drama_id, db.get_page(page_id, drama_id=drama_id) or {})
        page = scanlate_page_decode.decode_page(path)
        custom_fonts = render_svc._custom_fonts(drama_id)
        changed = scanlate_condense.condense_long_signs(
            bubbles, lambda b: scanlate_render.sign_fitted_size(page, b, b["translated_text"], custom_fonts),
            lambda wanted: scanlate_condense.ask_for_shorter(
                engine, source, wanted, usage, around=scanlate_condense.surroundings(bubbles, wanted, page_bubbles)))
    except stops:
        raise
    except Exception as exc:
        log.warning("Shortening sign texts failed: %s", redact_secrets(str(exc)))
        return
    before = [b.get("translated_text") for b in bubbles]
    try:
        rect_layout = bool(settings_service.get("scanlate_rect_layout"))
        balloons = scanlate_condense.trim_overflowing_speech(
            bubbles, lambda: scanlate_render.balloons_that_overflow(path, bubbles, custom_fonts, rect_layout),
            lambda wanted: scanlate_condense.ask_for_shorter(
                engine, source, wanted, usage, "bubble", scanlate_condense.surroundings(bubbles, wanted, page_bubbles)))
    except stops:
        raise
    except Exception as exc:
        log.warning("Shortening balloon texts failed: %s", redact_secrets(str(exc)))
        # The second of the two requests can fail after the first one's answers are in place.
        balloons = _translated_since(bubbles, before)
    for count, name in ((len(changed), "sign"), (len(balloons), "balloon")):
        if count:
            notes.append(("info", f"{count} {name} text{'s were' if count > 1 else ' was'} shortened "
                                  "to fit the space it sits in. Retype the full text in the Review "
                                  "screen if you prefer it."))


def _ocr_lost_text(existing: list, notes) -> bool:
    """OCR failed on some regions while the page already holds text (OCR'd,
    hand-corrected or translated): replacing it would blank those regions."""
    return (any(level == "error" for level, *_ in notes)
            and any(_has_text(b) for b in existing))


def _is_translated_caption(region: dict) -> bool:
    return (region.get("kind") == "caption" and _has_text(region)
            and bool((region.get("translated_text") or "").strip()))


def _unlocked(regions: list) -> list:
    """What a redo replaces. The run puts a locked region back as it was, so that one is neither
    lost by a redo nor something its read found."""
    return [b for b in regions if not b.get("locked")]


def _read_would_lose_work(existing: list, bubbles: list, notes: list | tuple) -> bool:
    """The part of _redo_would_lose_work the read alone settles, so that no AI call is paid for a
    page that keeps what it has."""
    existing, bubbles = _unlocked(existing), _unlocked(bubbles)
    if not bubbles or _ocr_lost_text(existing, notes):
        return True
    # Captions on the art come from a separate detector: when it fails, or the
    # run has the option off, their earlier translations are not replaced by nothing.
    return (any(_is_translated_caption(b) for b in existing)
            and not any(b.get("kind") == "caption" and _has_text(b) for b in bubbles))


def _is_now_left_as_drawn(existing: list, bubbles: list) -> bool:
    """Whether every box that has English was read again as one to leave as drawn: a title or credits page
    translated before they were left alone. Its redo is complete although it holds no English."""
    from scanlate.scanlate_box_merge import _contained_share
    return all(any(b.get("skip") and _contained_share(old, b) >= _LOCKED_COVER_SHARE for b in bubbles)
               for old in _unlocked(existing) if (old.get("translated_text") or "").strip())


def _redo_would_lose_work(existing: list, bubbles: list, translated_ok: bool,
                          notes: list | tuple = ()) -> bool:
    """A redo replaces the page's regions. It must not swap translated
    regions for nothing (detection found none), for OCR-only text (the
    translation failed or was partial), for a page where OCR lost some
    regions, or for one where no region ended up translated; the page then
    keeps what it has."""
    if _read_would_lose_work(existing, bubbles, notes):
        return True
    if not any((b.get("translated_text") or "").strip() for b in _unlocked(existing)):
        return False
    if not translated_ok:
        return True
    return (not any((b.get("translated_text") or "").strip() for b in _unlocked(bubbles))
            and not _is_now_left_as_drawn(existing, bubbles))


def _detect_stage(drama_id: int, drama: dict, page_id: int, mode: str, detect_kwargs: dict,
                  jid: str, keep_text: bool = False):
    """Detection and OCR for one page: no AI call, so the run can do it for the
    next page while this one is being translated. Returns "skipped" (final
    outcome) or the detected page for _process_page to translate and save."""
    from scanlate import scanlate, scanlate_tuning
    page = db.get_page(page_id, drama_id=drama_id)
    if page is None:
        return "skipped"                        # deleted meanwhile
    existing = db.load_bubbles(page_id)
    # Regions that hold no text came from a failed or empty OCR; counting them
    # as done would make "Translate all" skip the page forever.
    if mode == "missing" and _read_but_untranslated(existing, page):
        # The text is already read: translate it without reading the page again.
        keep_text = True
    elif mode == "missing" and any(_has_text(b) for b in existing):
        if not page.get("rendered_filename"):
            render_svc.check_cancel(jid)        # a read-ahead may start after a cancel
            notes = []
            render_svc.render_page(drama_id, page_id, notes, lambda: render_svc.check_cancel(jid))
            render_svc.append_notes(page_id, notes)
        return "skipped"
    expected_ids, expected_rev = [b["id"] for b in existing], int(page.get("rev") or 0)
    if keep_text and any((b.get("source_text") or "").strip() for b in existing):
        # Detection and OCR are most of a page's time and cost nothing to skip when the text
        # is already read; the regions go back through translate and typeset as they are.
        return existing, expected_ids, expected_rev, [dict(b) for b in existing], []
    render_svc.check_cancel(jid)                # a read-ahead may start after a cancel
    src = render_svc.original_path(drama_id, page)
    lang = drama.get("source_language") or "zh"
    waiting = []

    def check_while_waiting():
        render_svc.check_cancel(jid)
        # Detection holds the pipeline lock behind another comic job's model run; without a
        # note the job reads "Page N of M" and looks hung. The next page's message replaces it.
        if not waiting:
            waiting.append(True)
            progress = (background_jobs.get_status(jid) or {}).get("progress")
            background_jobs.update_progress(jid, progress or 0.0, _WAITING_NOTE)

    queued = time.monotonic()
    with cancellable_lock.hold(pages_svc.pipeline_lock(), check_while_waiting):
        read_started = time.monotonic()
        bubbles, detect_notes = scanlate.detect_and_ocr_page(
            src, lang, page_id=page_id, right_to_left=scanlate_tuning.reads_right_to_left(lang, drama.get("media_type")),
            **detect_kwargs)
    # A slow read is otherwise invisible: the page note's detect time is the wait for a read
    # that already ran ahead, and the lock wait cannot be told apart from the read itself.
    from applog import get_logger
    get_logger().info("Comic read: page %s waited %.1fs for the reader and read %d regions in %.1fs",
                      page_id, read_started - queued, len(bubbles), time.monotonic() - read_started)
    if bubbles and not any((b.get("source_text") or "").strip() for b in bubbles):
        ocr_errored = any(level == "error" for level, _ in detect_notes)
        raise OcrReadFailed(_OCR_ERRORED if ocr_errored else _OCR_NO_TEXT)
    return existing, expected_ids, expected_rev, _with_locked_regions(existing, bubbles), detect_notes


_LOCKED_COVER_SHARE = 0.3


def _with_locked_regions(existing: list, bubbles: list) -> list:
    """A fresh read with the page's locked regions put back as they are. A detected box that
    mostly sits on a locked one is that same text read again, so it is dropped, not doubled,
    unless it is closer to an unlocked box: a balloon drawn inside a locked caption."""
    from scanlate.scanlate_box_merge import _box_iou, _contained_share
    locked, loose = [(i, dict(b)) for i, b in enumerate(existing) if b.get("locked")], _unlocked(existing)
    if not locked:
        return bubbles

    def covered(box: dict) -> bool:
        under = [_box_iou(box, keep) for _, keep in locked if _contained_share(box, keep) >= _LOCKED_COVER_SHARE]
        return bool(under) and max(under) >= max((_box_iou(box, b) for b in loose), default=0)

    def read_again(box: dict) -> bool:
        return box.get("locked") or any(_box_iou(box, b) >= _LOCKED_COVER_SHARE for b in found)

    merged = [b for b in bubbles if not covered(b)]
    found = list(merged)
    for i, keep in locked:
        # Its old place counts only the boxes before it that this read found too: a picture or a stamp
        # that is no longer read as text would otherwise push it down the page's order.
        merged.insert(min(sum(map(read_again, existing[:i])), len(merged)), keep)
    return merged


def _flag_repeated_site_marks(drama_id: int, page_id: int, bubbles: list,
                              unsaved: dict | None = None) -> None:
    """Skips a region that repeats, in place, a region of the few pages before
    this one: a site's stamp, which the per-page check misses when OCR drops
    the address. Runs when the page is processed, not when it is detected: the
    read-ahead detects the next page before this one's regions are saved.
    `unsaved` is {page id: regions as read} for earlier pages still being
    translated beside this one, whose stored regions are not yet the new ones."""
    unsaved = unsaved or {}
    from scanlate import scanlate_watermark
    bubbles = [b for b in bubbles if not b.get("locked")]     # the flags edit regions in place
    page = db.get_page(page_id) or {}
    width, height = int(page.get("width") or 0), int(page.get("height") or 0)
    earlier = []
    for p in db.list_pages(drama_id):
        if p["idx"] >= int(page.get("idx") or 0):
            break
        if (int(p.get("width") or 0), int(p.get("height") or 0)) == (width, height):
            earlier.append(p["id"])
    # The nearest few pages: a stamp is on every page, and loading all would
    # cost a query per page of a long chapter.
    earlier_regions = [unsaved[pid] if pid in unsaved else db.load_bubbles(pid)
                       for pid in earlier[-_STAMP_LOOKBACK_PAGES:]]
    scanlate_watermark.flag_site_marks(bubbles, earlier_regions, width, height)
    scanlate_watermark.flag_edge_fragments(bubbles, width, height)
    scanlate_watermark.flag_page_numbers(bubbles, width, height)
    scanlate_watermark.flag_already_english(
        bubbles, (db.get_drama(drama_id) or {}).get("source_language") or "zh")


def _rerender(drama_id: int, page_id: int, jid: str) -> None:
    """Typesets a page again after its text changed. A failed render clears the
    page's typeset image, which shows the old text, so the original is shown."""
    notes = []
    try:
        render_svc.render_page(drama_id, page_id, notes, lambda: render_svc.check_cancel(jid))
    except background_jobs.JobCancelled:
        raise
    except Exception as exc:
        db.update_page(page_id, rendered_filename=None)
        notes.append(("error", f"Render failed: {type(exc).__name__}: "
                      f"{engine_shared.redact_secrets(str(exc))}"))
    render_svc.append_notes(page_id, notes)


def _join_page_break_caption(drama_id: int, drama: dict, previous_id: int, page_id: int,
                             engine, engine_name: str, guide: tuple, jid: str,
                             typeset=None) -> None:
    """A caption the page break cut between `previous_id` and `page_id` (both
    translated and typeset earlier in this run) is translated as one line and
    its English split between them (scanlate.join_caption_across_pages). The
    halves are written together, and only if each region still holds the text
    read here and is not locked, so a caption edited or locked meanwhile is
    never left half joined; a page whose half was written is typeset again."""
    from scanlate import scanlate
    previous = db.get_page(previous_id, drama_id=drama_id)
    if previous is None or not int(previous.get("height") or 0):
        return
    upper, lower = db.load_bubbles(previous_id), db.load_bubbles(page_id)
    before = {b["id"]: b.get("translated_text") or "" for b in upper + lower}
    scanlate.join_caption_across_pages(
        {"id": previous_id, "bubbles": upper, "height": int(previous["height"])}, lower,
        engine, drama, _predecessor_context(drama_id, page_id), guide[0],
        paid_calls.usage_logger(drama_id, engine_name, engine, "scanlate_translate"),
        character_notes=guide[1])
    changed = [(pid, b) for pid, regions in ((page_id, lower), (previous_id, upper)) for b in regions
               if (b.get("translated_text") or "") != before[b["id"]]]
    if not changed:
        return
    _swap_words(drama, [b for _, b in changed])
    if not db.update_bubbles_together([
            {"bubble_id": b["id"], "page_id": pid, "fields": {"translated_text": b["translated_text"]},
             "expected": {"translated_text": before[b["id"]], "locked": False}} for pid, b in changed]):
        return
    for pid in dict.fromkeys(pid for pid, _ in changed):
        (typeset or (lambda fn: fn()))(lambda pid=pid: _rerender(drama_id, pid, jid))


def _process_page(drama_id: int, drama: dict, page_id: int, mode: str, engine, engine_name: str,
                  detect_kwargs: dict, guide: tuple, jid: str, detected=None,
                  previous_id: int | None = None, chapter_brief: str = "",
                  keep_text: bool = False, typeset=None, memory=None) -> str:
    """One page. Returns "skipped", "stale", "kept" (a redo that failed; the
    old regions stay), "untranslated" (its translation failed), "done" or "translated".
    `detected` is the page's _detect_stage result when the run already started it
    (a Future), else it runs here. `previous_id` is the page just before it in the run, when this
    run translated that page: a caption cut between the two is then joined."""
    translated = _translate_stage(drama_id, drama, page_id, mode, engine, engine_name,
                                  detect_kwargs, guide, jid, detected, chapter_brief, keep_text,
                                  memory=memory)
    return _save_stage(drama_id, drama, page_id, engine, engine_name, guide, jid, translated,
                       previous_id, typeset)


def _translate_stage(drama_id: int, drama: dict, page_id: int, mode: str, engine,
                     engine_name: str, detect_kwargs: dict, guide: tuple, jid: str, detected=None,
                     chapter_brief: str = "", keep_text: bool = False, side_by_side=None,
                     memory=None):
    """Detection's result for one page, translated in memory: nothing is stored, so
    pages can do this side by side. Returns _detect_stage's final outcome string or
    the dict _save_stage stores. `side_by_side` is (summary, newest stored page id,
    {page id: regions as read}) for a page whose predecessor is still being translated:
    the page's context is then built from those instead of the stored predecessor's English."""
    started = time.monotonic()
    result = (detected.result() if detected is not None
              else _detect_stage(drama_id, drama, page_id, mode, detect_kwargs, jid, keep_text))
    detect_wait = time.monotonic() - started
    if isinstance(result, str):
        return result
    existing, expected_ids, expected_rev, bubbles, detect_notes = result
    summary, stored_page_id, unsaved = side_by_side or ("", None, {})
    _flag_repeated_site_marks(drama_id, page_id, bubbles, unsaved)
    reused = keep_text and not detect_notes and bool(existing)
    notes = ([("info", "Detector: skipped, the text already read was reused.")] if reused
             else [_detector_note(detect_kwargs["detect_backend"], detect_notes)])
    notes += detect_notes
    new_context, translated_ok = None, True
    # A result that will be thrown away is not worth a paid translation call.
    ai_started = time.monotonic()
    english_before = [b.get("translated_text") for b in bubbles]
    if bubbles and not (existing and _read_would_lose_work(existing, bubbles, detect_notes)):
        previous = _predecessor_page(drama_id, page_id) if unsaved else None
        context = (_side_by_side_context(summary, stored_page_id, unsaved[previous["id"]])
                   if previous is not None and previous["id"] in unsaved
                   else _translation_context(drama_id, page_id))
        translated_ok, new_context = _translate(
            bubbles, engine, engine_name, drama, guide[0], context, drama_id, notes, guide[1],
            chapter_brief,
            page_image=_page_image(drama_id, page_id, engine_name, getattr(engine, "model", None)),
            memory=memory)
    if translated_ok:
        # Only the English this call just wrote: a region kept from an earlier run, or typed by
        # hand, is the person's text and is not rewritten.
        _condense_signs(drama_id, page_id, _translated_since(bubbles, english_before), engine,
                        engine_name, drama, notes, page_bubbles=bubbles)
    # Also for a page only partly answered: the regions that were answered are saved with their
    # English, and after the condense, so a shortened sign gets the swap too.
    _swap_words(drama, _translated_since(bubbles, english_before))
    return {"existing": existing, "expected_ids": expected_ids, "expected_rev": expected_rev,
            "bubbles": bubbles, "notes": notes, "translated_ok": translated_ok,
            "new_context": new_context, "detect_wait": detect_wait,
            "ai_seconds": time.monotonic() - ai_started}


def _save_stage(drama_id: int, drama: dict, page_id: int, engine, engine_name: str,
                guide: tuple, jid: str, translated, previous_id: int | None = None,
                typeset=None) -> str:
    """Stores a page _translate_stage translated and typesets it. Runs page by page
    in the run's order. `typeset(fn)` runs fn, a page's typesetting, now or queues it
    in order; by default it runs here."""
    typeset = typeset or (lambda fn: fn())
    if isinstance(translated, str):
        return translated
    existing, bubbles, notes = translated["existing"], translated["bubbles"], translated["notes"]
    translated_ok, new_context = translated["translated_ok"], translated["new_context"]
    if existing and _redo_would_lose_work(existing, bubbles, translated_ok, notes):
        notes.append(("warning", "Redo did not produce a complete result for this page (no "
                                 "regions, OCR or translation incomplete), so its existing "
                                 "regions were kept unchanged. Try Redo this page again."))
        db.update_page(page_id, run_notes=pages_svc.notes_to_json(notes))
        return "kept"
    new_ids = db.replace_bubbles_if_unchanged(page_id, translated["expected_ids"], bubbles,
                                              expected_rev=translated["expected_rev"])
    if new_ids is None:
        db.update_page(page_id, run_notes=pages_svc.notes_to_json(
            [("warning", "This page was edited while the job ran, so the new results were "
                         "not saved. Use Redo this page to run it again.")]))
        return "stale"
    # The old typeset image shows the replaced text: if the render below fails,
    # the reader and the export must fall back to the original, not to it.
    fields = {"run_notes": pages_svc.notes_to_json(notes), "rendered_filename": None}
    if new_context is not None:
        fields["context_summary"] = new_context
    db.update_page(page_id, **fields)

    def render():
        render_started = time.monotonic()
        render_notes = []
        try:
            render_svc.render_page(drama_id, page_id, render_notes,
                                   lambda: render_svc.check_cancel(jid))
        except background_jobs.JobCancelled:
            raise                                    # a cancel is not a render failure
        except Exception as exc:
            render_notes.append(("error", f"Render failed: {type(exc).__name__}: "
                                 f"{engine_shared.redact_secrets(str(exc))}"))
        # Says which step makes a slow run slow. Detection runs ahead, so its figure is the
        # wait for it.
        render_notes.append(("info", f"Time: detect and OCR wait {translated['detect_wait']:.1f}s, "
                                     f"AI call {translated['ai_seconds']:.1f}s, typeset "
                                     f"{time.monotonic() - render_started:.1f}s."))
        render_svc.append_notes(page_id, render_notes)
    typeset(render)
    # After this page's typesetting is started (a queued one is still finished when the run
    # ends early), so a refusal or timeout in the extra call cannot leave the page's new text
    # without its image.
    if previous_id is not None and new_context is not None:
        _join_page_break_caption(drama_id, drama, previous_id, page_id, engine, engine_name,
                                 guide, jid, typeset)
    if new_context is not None:
        return "translated"
    return "done" if translated_ok else "untranslated"


def _side_by_side(width, page_ids, detected, drama_id, drama, mode, engine, engine_name,
                  detect_kwargs, guide, jid, brief, keep_text, memory=None) -> "_SideBySide":
    return _SideBySide(
        width, page_ids, detected,
        lambda pid, read, side_by_side: _translate_stage(
            drama_id, drama, pid, mode, engine, engine_name, detect_kwargs, guide, jid, read,
            brief, keep_text, side_by_side=side_by_side, memory=memory),
        # A page the run stopped short of is stored without typesetting.
        keep=lambda pid, translated: _save_stage(
            drama_id, drama, pid, engine, engine_name, guide, jid, translated, None,
            lambda fn: None))


# Each page beyond the first of a group loses the English of the page before it, so the
# group is kept small; the hosted model's wait, most of a page's time, still overlaps.
PAGES_SIDE_BY_SIDE = 3


def _pages_side_by_side(engine, brief: str) -> int:
    """How many pages of a run are translated at once. One, so each page carries the English
    of the page before it, unless the chapter brief gives every page the story and the engine
    takes independent requests side by side (translate_pipeline.can_run_in_parallel)."""
    if brief and translate_pipeline.can_run_in_parallel(engine):
        return PAGES_SIDE_BY_SIDE
    return 1


def _read_regions(future, page_id: int) -> list:
    """The regions a page's detection read, or its stored ones when it read nothing new."""
    try:
        result = future.result()
    except Exception:
        result = None
    return result[3] if isinstance(result, tuple) else db.load_bubbles(page_id)


def _count_page(counts: dict, jid: str, page_id: int, run_page, first_error: list | None = None):
    """Runs one page and counts its outcome, which it returns; "failed" after a note on the
    page, None when the run stops before this page. Raises what ends the whole run."""
    try:
        outcome = run_page()
    except TranslationCancelled:
        raise background_jobs.JobCancelled(jid)
    except TranslateRunStopped:
        return None
    except (background_jobs.JobCancelled, HeadroomError):
        raise
    except Exception as exc:
        outcome = "failed"
        if first_error is not None and not first_error:
            first_error.append(_failure_note(exc))
        try:
            db.update_page(page_id, run_notes=pages_svc.notes_to_json(
                [("error", _failure_note(exc))]))
        except Exception as note_exc:
            from applog import get_logger
            get_logger().warning("Could not save the error note for page %s: %s", page_id,
                                 engine_shared.redact_secrets(str(note_exc)))
        # The abandoned request may still be running; every later page
        # would be refused, so the run ends with this error.
        if isinstance(exc, LLMTaskTimeout):
            counts[outcome] += 1
            raise
    counts[outcome] += 1
    return outcome


class _Typesetter:
    """Runs a page's typesetting now, or with `background` queues it on one thread in the
    order given. Leaving waits for the queue, so every page whose text was stored is typeset
    even when the run ends early, and a cancel seen while typesetting ends the run."""

    def __init__(self, background: bool):
        self._pool = (ThreadPoolExecutor(max_workers=1, thread_name_prefix="scanlate-typeset")
                      if background else None)
        self._queued = []

    def __call__(self, fn) -> None:
        if self._pool is None:
            fn()
        else:
            self._queued.append(self._pool.submit(contextvars.copy_context().run, fn))

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_):
        if self._pool is not None:
            self._pool.shutdown(wait=True)
        if exc_type is None:
            for done in self._queued:
                if isinstance(done.exception(), background_jobs.JobCancelled):
                    raise done.exception()


class _SideBySide:
    """The pages of a run translated `width` at a time. Translating stores nothing, so pages
    can do it at once; storing (save) stays one page at a time in the run's order. A page
    started while the page before it is still being translated is told that page's text as
    read, with the newest summary and the English of the newest page stored, instead of the
    English it doesn't have."""

    def __init__(self, width: int, page_ids: list, detected: dict, translate, keep=None):
        self.width = width
        self._keep = keep                  # (page id, translated) stores a page the run stopped short of
        self._page_ids = page_ids
        self._detected = detected          # page id -> its detection Future (every page read)
        self._translate = translate        # (page id, detection Future, side_by_side) -> result
        self._pool = (ThreadPoolExecutor(max_workers=width, thread_name_prefix="scanlate-page")
                      if width > 1 else None)
        self._started = {}                 # page id -> its translation Future, not yet stored
        self._summary = ""
        self._stored = None                # the newest page stored, whose English later pages see
        self._timing_job = job_timing.current_job()

    def start_through(self, end: int) -> None:
        """Starts every page before index `end` that has not started."""
        if self._pool is None:
            return
        for m in range(min(end, len(self._page_ids))):
            pid = self._page_ids[m]
            if pid not in self._started and pid in self._detected:
                self._start(self._pool, pid, [p for p in self._page_ids[:m] if p in self._started])

    def _start(self, pool, pid: int, unsaved_before: list) -> None:
        detected = {p: self._detected[p] for p in unsaved_before + [pid]}
        summary, stored, timing_job = self._summary, self._stored, self._timing_job

        def run():
            job_timing.set_current_job(timing_job)
            unsaved = {p: _read_regions(detected[p], p) for p in unsaved_before}
            return self._translate(pid, detected[pid], (summary, stored, unsaved))
        self._started[pid] = pool.submit(contextvars.copy_context().run, run)

    def save(self, pid: int, save):
        """save(translated) for a started page, once its translation is back."""
        future = self._started[pid]
        try:
            translated = future.result()
        finally:
            del self._started[pid]
            self._detected.pop(pid, None)
        outcome = save(translated)
        if isinstance(translated, dict) and translated["new_context"]:
            self._summary = translated["new_context"]
        if outcome in ("translated", "done"):
            self._stored = pid
        return outcome

    def __enter__(self):
        return self

    def __exit__(self, *_):
        # A page still asking waits here so no call of this job outlives its limits; pages
        # not yet asking are never started. Every page that did finish is already paid for.
        if self._pool is not None:
            self._pool.shutdown(wait=True, cancel_futures=True)
        self._keep_finished()

    def _keep_finished(self) -> None:
        """Stores the pages translated ahead of a stop or cancel, in the run's order, with no
        typesetting (an unrendered page shows its original until it is rendered)."""
        if self._keep is None:
            return
        for pid in self._page_ids:
            future = self._started.pop(pid, None)
            if future is None or future.cancelled() or future.exception() is not None:
                continue
            try:
                self._keep(pid, future.result())
            except Exception as exc:
                from applog import get_logger
                get_logger().warning("Could not keep page %s translated before the stop: %s", pid,
                                     engine_shared.redact_secrets(str(exc)))


def _failure_note(exc: Exception) -> str:
    if isinstance(exc, OcrReadFailed):
        return str(exc)
    return f"This page failed: {type(exc).__name__}: {engine_shared.redact_secrets(str(exc))}"


# The share of the progress bar the read-through takes when a run has one: it OCRs (and may
# typeset) every page before the first translation, which is about half the run's time.
_READ_SHARE = 0.5


def _page_texts_when_read(drama_id: int, page_ids: list, ahead: dict, jid: str) -> list:
    """The OCR text of each page, in order, as the page's detect futures finish.
    A page whose detection failed or was skipped as already done contributes
    what is stored for it. Checks for a cancel while it waits."""
    from concurrent.futures import wait
    texts = []
    for i, pid in enumerate(page_ids):
        background_jobs.update_progress(jid, _READ_SHARE * i / len(page_ids),
                                        f"Reading page {i + 1} of {len(page_ids)}")
        future = ahead[pid]
        while not future.done():
            render_svc.check_cancel(jid)
            wait([future], timeout=1)
        result = None if future.exception() else future.result()
        regions = result[3] if isinstance(result, tuple) else db.load_bubbles(pid)
        texts.append(" ".join((b.get("source_text") or "").strip() for b in regions
                              if not b.get("skip") and (b.get("source_text") or "").strip()))
    return texts


def _chapter_brief(jid: str, drama_id: int, drama: dict, page_ids: list, ahead: dict,
                   start_detect, engine, engine_name: str) -> str:
    """Reads the whole run's pages first, then returns one brief of the chapter
    for every page's translation call to carry. The brief is cached beside the
    title under a hash of the pages' text, the language, the engine and its model, so running
    the same chapter again on the same engine costs no call. Never stops the run: any failure but a cancel, a memory
    refusal or a timeout (which end the run for every page anyway) gives ""."""
    import hashlib
    from scanlate import scanlate_translate
    from engine_backends.run_limits import TranslateRunStopped
    background_jobs.update_progress(jid, 0.0, "Reading the whole chapter first")
    job_timing.mark_stage(jid, "Read every page")
    previous = None
    for pid in page_ids:
        # setdefault would call start_detect even for the page already started,
        # detecting the first page twice.
        if pid not in ahead:
            ahead[pid] = start_detect(pid, previous)
        previous = ahead[pid]
    texts = _page_texts_when_read(drama_id, page_ids, ahead, jid)
    background_jobs.update_progress(jid, _READ_SHARE, "Writing the chapter brief")
    job_timing.mark_stage(jid, "Chapter brief")
    # The brief's prompt is the pages' text and the source language (no glossary), so only
    # those and what writes it make the key.
    key_text = chr(10).join([engine_name, getattr(engine, "model", "") or "",
                             drama.get("source_language") or "zh", *texts])
    key = hashlib.sha1(key_text.encode("utf-8")).hexdigest()[:16]
    cache = os.path.join(db.drama_dir(drama_id), f"chapter_brief_{key}.txt")
    try:
        with open(cache, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        pass
    try:
        brief = scanlate_translate.build_chapter_brief(
            texts, engine, drama, paid_calls.usage_logger(drama_id, engine_name, engine,
                                                          "scanlate_translate"))
    except TranslationCancelled:
        raise background_jobs.JobCancelled(jid)
    except TranslateRunStopped:
        return ""
    except (HeadroomError, LLMTaskTimeout, background_jobs.JobCancelled):
        raise
    except Exception as exc:
        from applog import get_logger
        get_logger().warning("Chapter brief failed: %s", engine_shared.redact_secrets(str(exc)))
        return ""
    if brief:
        # A run killed mid-write must not leave a cut-off brief for every later run to reuse;
        # the cache only saves a call, so failing to write it never ends the run.
        try:
            atomic_write(cache, brief)
        except OSError:
            pass
    return brief


def _run_job(*args, **kwargs):
    try:
        return _run_job_pages(*args, **kwargs)
    finally:
        # The run's OCR models would otherwise sit on the GPU until the app exits. The text
        # reader's helpers go idle on their own, and keeping them saves the next run a cold start.
        from image_ocr import ocr
        ocr.release_models(keep_text_reader=True)


def _start_text_reader_gpu(ocr_backend: str, lang: str) -> None:
    """The GPU engine takes seconds to load; started now it is ready by the first page read."""
    if ocr_backend in ("rapidocr", "rapidocr+hayai"):
        from image_ocr import ocr_worker
        ocr_worker.start_gpu_load("ko" if lang == "ko" else "medium")


def _fetch_hayai_weights(jid: str, ocr_backend: str) -> bool:
    """One visible download for a run that reads with Hayai OCR on a PC that lacks its weights (the first
    run after the update). A failed download leaves the run to read as it can: Korean falls back to
    RapidOCR alone, and the next run tries again once the hub answers."""
    from image_ocr import ocr
    if ocr_backend not in ("hayai_ocr", ocr.KO_HAYAI_BACKEND) or ocr.hayai_ocr_on_disk():
        return False
    background_jobs.update_progress(jid, 0.0, "Downloading the Hayai text reader (about 0.6 GB, once)")
    try:
        ocr.ensure_hayai_weights()
    except Exception as exc:
        log.warning("Hayai OCR's weights could not be downloaded: %s", redact_secrets(str(exc)))
    return True


def _finish_run(jid: str, drama_id: int, counts: dict, left_out: list, limits, first_errors: list):
    """The run's summary line and result; raises when every page failed."""
    stop_reason = limits.stop_reason
    # Problems lead so a long "6 translated" tail cannot hide them.
    parts = []
    if counts["failed"]:
        parts.append(f"{counts['failed']} failed")
    if counts["kept"]:
        parts.append(f"{counts['kept']} kept unchanged (redo failed)")
    if counts["stale"]:
        parts.append(f"{counts['stale']} edited meanwhile")
    no_translation = counts["done"] + counts["untranslated"]
    if no_translation:
        parts.append(f"{no_translation} with no translation (no text found or translation failed)")
    parts.append(f"{counts['translated']} translated")
    if counts["skipped"]:
        parts.append(f"{counts['skipped']} skipped (already done)")
    background_jobs.update_progress(jid, 1.0, "Pages: " + ", ".join(parts) + "."
                                    + (f" {stop_reason}." if stop_reason else ""))
    if (counts["failed"] and not stop_reason and not any(
            counts[k] for k in ("translated", "done", "untranslated", "skipped", "stale", "kept"))):
        # A run that got nowhere must not end as Finished; the Jobs list and the bell show the
        # error. One page succeeding keeps the run finished, with the failures in its summary.
        raise RuntimeError(pages_svc.clean_note(first_errors[0]))
    result = pages_svc.left_out_fields(drama_id, left_out)
    if stop_reason:
        result.update(paid_job_service.stop_fields(limits))
    if result:
        background_jobs.set_result(jid, result)


def _run_job_pages(jid: str, drama_id: int, mode: str, page_ids: list, engine_name: str, engine,
                   detect_backend: str, art_captions: bool = False, keep_text: bool = False):
    from scanlate import scanlate_detect
    scanlate_detect.forget_ml_failure()
    drama = db.get_drama(drama_id) or {}
    lang = drama.get("source_language") or "zh"
    guide = load_translation_guide(drama)
    memory = _TitleMemory.load(drama_id)
    ocr_backend = settings_service.resolve_ocr_backend(lang)
    _start_text_reader_gpu(ocr_backend, lang)
    if _fetch_hayai_weights(jid, ocr_backend):
        ocr_backend = settings_service.resolve_ocr_backend(lang)   # Auto now knows whether Hayai can read
    detect_kwargs = {"detect_backend": settings_service.resolve_detect_backend(detect_backend, lang),
                     "hf_token": settings_service.resolve_key("hf_token") or None,
                     "ocr_backend": ocr_backend,
                     "tesseract_cmd": settings_service.get("tesseract_cmd") or None,
                     "art_captions": art_captions}
    if lang == "ko":
        detect_kwargs["name_memory"] = KoreanNameMemory(t["term_original"] for t in (guide[0] or []) if t.get("term_original"))
    counts = {"translated": 0, "done": 0, "untranslated": 0, "skipped": 0, "stale": 0, "kept": 0, "failed": 0}
    left_out = []
    total = len(page_ids)
    first_errors = []
    # Cancel and a total deadline for every AI call of the run, not only between
    # pages. One request per page, and with thinking on DeepSeek may take the
    # whole client timeout to answer, so the deadline is the per-request one.
    with paid_job_service.job_calls(jid, drama_id, engine, engine_name, "scanlate_translate",
                                    deadline=llm_tasks.request_deadline_for(engine),
                                    lenient_empty=False, no_thinking=True) as limits, \
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="scanlate-detect") as detector:
        # Detection of the next page runs while this page waits on the AI engine.
        # Only the AI call needs the previous page's context, so that chain stays in order.
        # A page whose predecessor's detection ended the run (a memory refusal, a cancel) is not
        # started, so a refusal is not followed by a second model load. Other failures are per page.
        def start_detect(pid, prev=None):
            def run():
                if prev is not None and isinstance(
                        prev.exception(), (HeadroomError, background_jobs.JobCancelled)):
                    raise _DetectSkipped()
                return _detect_stage(drama_id, drama, pid, mode, detect_kwargs, jid, keep_text)
            # A worker thread starts with an empty context; copy this job's so the read-ahead
            # keeps the offline switch (a remote run never downloads a model) and the rest.
            return detector.submit(contextvars.copy_context().run, run)
        ahead = {page_ids[0]: start_detect(page_ids[0])} if page_ids else {}
        saved_before = None          # the page before this one, if this run translated it
        read_first = total > 1 and settings_service.get("scanlate_chapter_brief")
        brief = (_chapter_brief(jid, drama_id, drama, page_ids, ahead, start_detect, engine,
                                engine_name) if read_first else "")
        # The bar continues from where the read-through left it instead of dropping back to 0%.
        base = _READ_SHARE if read_first else 0.0
        job_timing.mark_stage(jid, "Translate and typeset pages")
        width = _pages_side_by_side(engine, brief)
        # With every page read first, nothing else wants the pipeline lock, so a page is
        # typeset while the next one is translated instead of between the two.
        # First in the list so it exits last, after side-by-side pages have finished learning.
        with memory.saving(drama_id), _Typesetter(background=bool(read_first)) as typeset, \
                _side_by_side(width, page_ids, ahead, drama_id, drama, mode, engine, engine_name,
                              detect_kwargs, guide, jid, brief, keep_text, memory) as side:
            for n, pid in enumerate(page_ids, start=1):
                render_svc.check_cancel(jid)
                if side.width > 1:
                    side.start_through(n - 1 + side.width)
                elif n < total and page_ids[n] not in ahead:
                    ahead[page_ids[n]] = start_detect(page_ids[n], ahead.get(pid))
                background_jobs.update_progress(jid, base + (1 - base) * (n - 1) / total,
                                                f"Page {n} of {total}")
                previous_id, saved_before = saved_before, None

                def run_page(pid=pid, previous_id=previous_id):
                    if side.width > 1:
                        return side.save(pid, lambda translated: _save_stage(
                            drama_id, drama, pid, engine, engine_name, guide, jid, translated,
                            previous_id, typeset))
                    return _process_page(drama_id, drama, pid, mode, engine, engine_name,
                                         detect_kwargs, guide, jid,
                                         detected=ahead.pop(pid, None), previous_id=previous_id,
                                         chapter_brief=brief, keep_text=keep_text,
                                         typeset=typeset, memory=memory)
                outcome = _count_page(counts, jid, pid, run_page, first_errors)
                if outcome is None:
                    break  # the pages still to do stay as they are
                if outcome == "translated":
                    saved_before = pid
                elif outcome in ("untranslated", "kept", "stale", "failed"):
                    left_out.append(pid)
    _finish_run(jid, drama_id, counts, left_out, limits, first_errors)
