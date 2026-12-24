"""
api/routers/reader_routes.py -- the Reader's API (prefix /api/reader).

The page HTML route was added later (GET .../page), served for a
sandboxed iframe from cached definitions only. The rest of the Reader is over
`services/reader_service.py`
(its module docstring holds the permission contract, decided by the user
on 2026-09-29):

- reads (overview, notes, media availability, vocab list, wiki list):
  `library.read`;
- the page, caption tracks and every export (vocab CSV,
  .apkg, wiki Markdown): `lines.read`;
- reader-data writes (progress, notes, lookup, rich-export queue, clear
  wiki): `lines.edit`;
- LLM tools (who-is, explain, recap, relationships, wiki update, Q&A):
  `jobs.start` plus the engine check (`_require_reader_engine`); an omitted
  engine means Claude, or Ollama for an account that may not use it. The lookup route is
  `lines.edit` and, only with `use_llm`, also needs `jobs.start` and the
  engine check.

LLM routes are synchronous, as the service is: the request waits for
the engine. Because each one holds a server worker thread for as long as
the engine takes, at most LLM_MAX_IN_FLIGHT of them (the six LLM routes,
the lookup with use_llm, and the rich .apkg export, which cuts audio
with ffmpeg) run at once server-wide, and at most one per caller (user
id, or "local" with auth off); a request over either cap gets 429
`rate_limited` at once rather than queueing (the pool, api/llm_slots.py, is
shared with the Review blocked-line retry). The service bounds the work
inside one request (recap input, wiki chunks per call, rich cards and
ffmpeg time). The rich .apkg only embeds audio clips for a caller holding
`media.stream` (media bytes need it); otherwise the deck is text-only and
the response carries `X-Audio-Omitted: true`. `X-Clips-Missing: true` means some
cards lost their clip (ffmpeg failed or the time budget ran out); only the flag is sent. Downloads are named like the Export UI's (`<Title> - vocabulary.csv`) through
`export_service.content_disposition`, never a path. Media files themselves are played through
/api/media and /api/dub; the series glossary is not exposed here either (the glossary routes cover it).
"""

from typing import Literal, Optional

from fastapi import APIRouter, Path, Query, Request, Response
from fastapi.responses import HTMLResponse
from api import llm_slots
from api.auth import engine_for_caller, principal_user_id, require_engines_allowed, require_permission
from api.security_headers import READER_PAGE_HEADERS
from api.llm_slots import LLM_MAX_IN_FLIGHT, ACTIVE_CALLERS, ACTIVE_LOCK, SLOTS  # noqa: F401 -- re-exported for tests
from api.schemas import (EarMarks, EarMarksStarted, ErrorResponse, ReaderAnswer, ReaderAskAnswer, ReaderAskRequest, ReaderExplainRequest,
                         ReaderLookupRequest, ReaderLookupResult, ReaderMediaAvailability,
                         ReaderNotes, ReaderNotesRequest, ReaderOverview, ReaderPageResponse,
                         ReaderProgress, ReaderProgressRequest, ReaderRecap, ReaderWatchPosition,
                         ReaderWatchPositionRequest, ReaderRecapRequest, ReaderRelationshipMap, ReaderRichExportRequest,
                         ReaderRichExportResult, ReaderScopedLlmRequest, ReaderVocabList,
                         ReaderWhoRequest, ReaderWikiClearRequest, ReaderWikiClearResult,
                         ReaderWikiList, ReaderWikiUpdateRequest, ReaderWikiUpdateResult, StudyLine, WatchBookmark,
                         WatchBookmarkDeleted, WatchBookmarkNoteRequest, WatchBookmarkRequest,
                         WatchBookmarks, error_responses)
from services import ear_marks_service, export_service, reader_service, study_service, watch_bookmark_service
from lib.errors import ForbiddenError, NotFoundError

router = APIRouter(prefix="/api/reader", tags=["reader"])

Track = Literal["Source", "English", "Bilingual"]

_READ_ERRS = error_responses(404, 422)
_LLM_ERRS = error_responses(400, 403, 404, 422, 429, 500, 503)

# Long synchronous work (LLM calls, ffmpeg): global and per-caller caps, one
# pool shared with the other synchronous LLM routes (api/llm_slots.py).
_BUSY = "The reader's AI tools are busy; try again in a moment."


def _llm_slot(request: Request):
    return llm_slots.llm_slot(request, _BUSY)


def _holds(request: Request, permission: str) -> bool:
    principal = getattr(request.state, "principal", None) or {}
    return permission in principal.get("permissions", ())


def _download(content, media_type: str, disposition: str) -> Response:
    return Response(content=content, media_type=media_type,
                    headers={"Content-Disposition": disposition,
                             "X-Content-Type-Options": "nosniff"})


def _require_reader_engine(request: Request, engine: Optional[str], model: Optional[str]) -> tuple:
    """(engine, model) a Reader LLM call runs: an omitted engine is the Reader's default (Claude),
    or Ollama for an account that may not use it (`engine_for_caller`), so a member's Reader needs
    no engine picker; a named engine is held to `engines.paid`."""
    engine, model = engine_for_caller(request, engine, engine or reader_service.DEFAULT_LLM_ENGINE, model)
    require_engines_allowed(request, engine, model=model)
    return engine, model


def _require_llm_allowed(request: Request, engine: Optional[str], model: Optional[str] = None) -> tuple:
    """For a route whose declared permission isn't jobs.start (the lookup):
    an LLM call still needs jobs.start, then the paid-engine check."""
    if not _holds(request, "jobs.start"):
        raise ForbiddenError("Not allowed.")
    return _require_reader_engine(request, engine, model)


@router.get("/dramas/{drama_id}/page", dependencies=[require_permission("lines.read")], response_model=ReaderPageResponse,
            summary="One page of a drama's Reader view, definitions from cache only",
            responses=error_responses(404, 422))
def get_reader_page(
        drama_id: int = Path(ge=1),
        page: int = Query(1, ge=1),
        chapter_size: int = Query(reader_service.DEFAULT_CHAPTER_SIZE, ge=10, le=200,
                                  description="Lines per page, matching the Reader tab's own "
                                              "'Lines per page' control."),
        theme: str = Query("light", description="One of reader.py's THEMES keys."),
        font_size: int = Query(22, ge=10, le=48),
        line_height: float = Query(2.4, ge=1.0, le=4.0),
        max_width: int = Query(1200, ge=400, le=2400),
        font: str = Query("system", description="One of reader.py's FONT_STACKS keys."),
        readings: bool = Query(True, description="Pinyin or kana above each word; words stay clickable without them."),
        html: bool = Query(True, description="Off: `html` is empty; the web app loads the document "
                                             "from the page.html route instead."),
        edit: bool = Query(False, description="Single lines with an edit button, not joined paragraphs."),
        line: Optional[int] = Query(None, ge=0, description="A line position: answer with the page "
                                                             "that holds it instead of `page`.")):
    return reader_service.get_reader_page(
        drama_id, page=page, chapter_size=chapter_size, theme=theme, font_size=font_size,
        line_height=line_height, max_width=max_width, font=font, readings=readings,
        include_html=html, editable=edit, line=line)


@router.get("/dramas/{drama_id}/page.html", dependencies=[require_permission("lines.read")],
            response_class=HTMLResponse,
            summary="The same page as a document, for the Reader's sandboxed iframe",
            responses=error_responses(404, 422))
def get_reader_page_html(
        drama_id: int = Path(ge=1),
        page: int = Query(1, ge=1),
        chapter_size: int = Query(reader_service.DEFAULT_CHAPTER_SIZE, ge=10, le=200),
        theme: str = Query("light"),
        font_size: int = Query(22, ge=10, le=48),
        line_height: float = Query(2.4, ge=1.0, le=4.0),
        max_width: int = Query(1200, ge=400, le=2400),
        font: str = Query("system"),
        readings: bool = Query(True),
        edit: bool = Query(False)):
    """Served from a URL rather than pasted into a srcdoc iframe so that the
    page carries its own Content-Security-Policy: the Reader page runs
    inline scripts, and a srcdoc frame would inherit the app's policy,
    which then could not forbid them (api/security_headers.py)."""
    result = reader_service.get_reader_page(
        drama_id, page=page, chapter_size=chapter_size, theme=theme, font_size=font_size,
        line_height=line_height, max_width=max_width, font=font, readings=readings,
        editable=edit)
    return HTMLResponse(result["html"], headers=dict(READER_PAGE_HEADERS))


# --- overview, progress, notes ----------------------------------------------

@router.get("/dramas/{drama_id}/overview", dependencies=[require_permission("library.read")], response_model=ReaderOverview,
            summary="Length, line count, progress and resume point", responses=_READ_ERRS)
def get_overview(request: Request, drama_id: int = Path(ge=1)):
    return reader_service.get_reading_overview(drama_id, user_id=principal_user_id(request) or 0)


@router.post("/dramas/{drama_id}/progress", dependencies=[require_permission("lines.edit")], response_model=ReaderProgress,
             summary="Record that a page was viewed (progress row only)", responses=_READ_ERRS)
def post_progress(body: ReaderProgressRequest, request: Request, drama_id: int = Path(ge=1)):
    return reader_service.save_reading_position(drama_id, body.page, body.chapter_size,
                                                user_id=principal_user_id(request) or 0, at_ms=body.server_at_ms())


@router.get("/dramas/{drama_id}/watch-position", dependencies=[require_permission("library.read")],
            response_model=ReaderWatchPosition, summary="Where this account stopped watching or listening",
            responses=_READ_ERRS)
def get_watch_position(request: Request, drama_id: int = Path(ge=1)):
    return reader_service.get_watch_position(drama_id, user_id=principal_user_id(request) or 0)


# library.read, not lines.edit: the place is the caller's own row (their user_id), so anyone who may watch may keep it.
@router.post("/dramas/{drama_id}/watch-position", dependencies=[require_permission("library.read")],
             response_model=ReaderWatchPosition, summary="Save where this account is in the player",
             responses=_READ_ERRS)
def post_watch_position(body: ReaderWatchPositionRequest, request: Request, drama_id: int = Path(ge=1)):
    return reader_service.save_watch_position(drama_id, body.seconds, user_id=principal_user_id(request) or 0,
                                              at_ms=body.server_at_ms())


@router.get("/dramas/{drama_id}/notes", dependencies=[require_permission("library.read")], response_model=ReaderNotes,
            summary="The drama's personal notes", responses=_READ_ERRS)
def get_notes(request: Request, drama_id: int = Path(ge=1)):
    return reader_service.get_notes(drama_id, user_id=principal_user_id(request) or 0)


@router.post("/dramas/{drama_id}/notes", dependencies=[require_permission("lines.edit")], response_model=ReaderNotes,
             summary="Replace the drama's personal notes", responses=_READ_ERRS)
def post_notes(body: ReaderNotesRequest, request: Request, drama_id: int = Path(ge=1)):
    return reader_service.save_notes(drama_id, body.notes, user_id=principal_user_id(request) or 0)


# --- watch / listen -----------------------------------------------------------

@router.get("/dramas/{drama_id}/media", dependencies=[require_permission("library.read")], response_model=ReaderMediaAvailability,
            summary="Which media and caption tracks exist (booleans and labels, no paths)",
            responses=_READ_ERRS)
def get_media(drama_id: int = Path(ge=1)):
    return reader_service.get_media_availability(drama_id)


@router.get("/dramas/{drama_id}/captions/{track}", dependencies=[require_permission("lines.read")],
            summary="One caption track as WebVTT, from the current lines",
            responses={200: {"content": {"text/vtt": {}}}, **_READ_ERRS})
def get_caption_track(track: Track, drama_id: int = Path(ge=1)):
    tracks = reader_service.get_caption_tracks(drama_id)["tracks"]
    if track not in tracks:
        raise NotFoundError(f"This title has no {track} caption track.")
    return Response(content=tracks[track], media_type="text/vtt; charset=utf-8",
                    headers={"X-Content-Type-Options": "nosniff"})


# --- ear marks: display-only, from the title's own stereo file -------------------

@router.get("/dramas/{drama_id}/ear-marks", dependencies=[require_permission("lines.read")], response_model=EarMarks,
            summary="Lines heard mostly in the left or right ear, by line id", responses=_READ_ERRS)
def get_ear_marks(drama_id: int = Path(ge=1)):
    return ear_marks_service.get_ear_marks(drama_id)


@router.post("/dramas/{drama_id}/ear-marks", dependencies=[require_permission("jobs.start")],
             response_model=EarMarksStarted, summary="Work out the ear marks (poll the GET)",
             responses=error_responses(400, 404, 409, 422, 429))
def post_ear_marks(drama_id: int = Path(ge=1)):
    return ear_marks_service.start_ear_marks(drama_id)


# --- bookmarks: the caller's own, so one account's never show to another ----------

@router.get("/dramas/{drama_id}/bookmarks", dependencies=[require_permission("library.read")], response_model=WatchBookmarks,
            summary="The caller's bookmarks on a title", responses=_READ_ERRS)
def get_bookmarks(request: Request, drama_id: int = Path(ge=1)):
    return watch_bookmark_service.list_bookmarks(drama_id, principal_user_id(request) or 0)


@router.post("/dramas/{drama_id}/bookmarks", dependencies=[require_permission("lines.edit")], response_model=WatchBookmark,
             summary="Save a moment with an optional note", responses=error_responses(404, 409, 422))
def post_bookmark(body: WatchBookmarkRequest, request: Request, drama_id: int = Path(ge=1)):
    return watch_bookmark_service.add_bookmark(drama_id, body.at_seconds, body.note, principal_user_id(request) or 0)


@router.patch("/dramas/{drama_id}/bookmarks/{bookmark_id}", dependencies=[require_permission("lines.edit")],
              response_model=WatchBookmark, summary="Change a bookmark's note", responses=_READ_ERRS)
def patch_bookmark(body: WatchBookmarkNoteRequest, request: Request, drama_id: int = Path(ge=1), bookmark_id: int = Path(ge=1)):
    return watch_bookmark_service.set_note(drama_id, bookmark_id, body.note, principal_user_id(request) or 0)


@router.delete("/dramas/{drama_id}/bookmarks/{bookmark_id}", dependencies=[require_permission("lines.edit")],
               response_model=WatchBookmarkDeleted, summary="Delete a bookmark", responses=_READ_ERRS)
def delete_bookmark(request: Request, drama_id: int = Path(ge=1), bookmark_id: int = Path(ge=1)):
    watch_bookmark_service.delete_bookmark(drama_id, bookmark_id, principal_user_id(request) or 0)
    return {"id": bookmark_id}


# --- click-to-define and vocab -------------------------------------------------

@router.post("/dramas/{drama_id}/lookup", dependencies=[require_permission("lines.edit")], response_model=ReaderLookupResult,
             summary="Look up and save definitions for one page (LLM fallback only with use_llm)",
             responses=_LLM_ERRS)
def post_lookup(body: ReaderLookupRequest, request: Request, drama_id: int = Path(ge=1)):
    if not body.use_llm:
        return reader_service.lookup_page_definitions(drama_id, body.page, body.chapter_size)
    engine, model = _require_llm_allowed(request, body.engine, body.model)
    with _llm_slot(request):
        return reader_service.lookup_page_definitions(
            drama_id, body.page, body.chapter_size, use_llm=True,
            engine_name=engine, model=model)


@router.get("/dramas/{drama_id}/lines/{line_id}/study", dependencies=[require_permission("lines.read")], response_model=StudyLine,
            summary="One line's words with readings and meanings (local data only, no paid call)", responses=_READ_ERRS)
def get_line_study(drama_id: int = Path(ge=1), line_id: int = Path(ge=1)):
    return study_service.line_study(drama_id, line_id)


@router.get("/dramas/{drama_id}/vocab", dependencies=[require_permission("library.read")], response_model=ReaderVocabList,
            summary="This drama's looked-up words", responses=_READ_ERRS)
def get_vocab(drama_id: int = Path(ge=1), rich_only: bool = Query(False)):
    return reader_service.list_vocab(drama_id, rich_only=rich_only)


@router.post("/dramas/{drama_id}/vocab/rich", dependencies=[require_permission("lines.edit")], response_model=ReaderRichExportResult,
             summary="Queue or un-queue words for the rich sentence Anki export",
             responses=_READ_ERRS)
def post_vocab_rich(body: ReaderRichExportRequest, drama_id: int = Path(ge=1)):
    return reader_service.set_rich_export(drama_id, body.words, queued=body.queued)


@router.get("/dramas/{drama_id}/vocab/export.csv", dependencies=[require_permission("lines.read")],
            summary="Anki-importable vocab CSV (download)",
            responses={200: {"content": {"text/csv": {}}}, **_READ_ERRS})
def get_vocab_csv(drama_id: int = Path(ge=1)):
    out = reader_service.export_vocab_csv(drama_id)
    return _download(out["content"], "text/csv; charset=utf-8",
                     export_service.drama_disposition(drama_id, "vocabulary", "", "csv"))


@router.get("/dramas/{drama_id}/vocab/export.apkg", dependencies=[require_permission("lines.read")],
            summary="Anki deck (download); rich=true builds the queued sentence cards "
                    "(audio clips only with media.stream)",
            responses={200: {"content": {"application/octet-stream": {}}},
                       429: {"model": ErrorResponse}, 503: {"model": ErrorResponse},
                       **_READ_ERRS})
def get_vocab_apkg(request: Request, drama_id: int = Path(ge=1), rich: bool = Query(False)):
    disposition = export_service.drama_disposition(
        drama_id, "Anki deck with sentences" if rich else "Anki deck", "", "apkg")
    if not rich:
        out = reader_service.export_vocab_apkg(drama_id)
        return _download(out["content"], "application/octet-stream", disposition)
    with _llm_slot(request):
        out = reader_service.export_vocab_apkg(
            drama_id, rich=True, include_audio=_holds(request, "media.stream"))
    resp = _download(out["content"], "application/octet-stream", disposition)
    if out.get("audio_omitted"):
        resp.headers["X-Audio-Omitted"] = "true"
    if out.get("clips_missing"):
        resp.headers["X-Clips-Missing"] = "true"
    if out.get("cards_capped"):
        resp.headers["X-Cards-Capped"] = str(reader_service.MAX_RICH_CARDS)
    return resp


# --- story tools (LLM, synchronous) ---------------------------------------------

@router.post("/dramas/{drama_id}/story/who", dependencies=[require_permission("jobs.start")], response_model=ReaderAnswer,
             summary="Who is this character (spoiler-scoped when up_to_line_idx is set)",
             responses=_LLM_ERRS)
def post_story_who(body: ReaderWhoRequest, request: Request, drama_id: int = Path(ge=1)):
    engine, model = _require_reader_engine(request, body.engine, body.model)
    with _llm_slot(request):
        return reader_service.who_is_character(drama_id, body.name, body.up_to_line_idx,
                                               engine_name=engine, model=model)


@router.post("/dramas/{drama_id}/story/explain", dependencies=[require_permission("jobs.start")], response_model=ReaderAnswer,
             summary="Explain a reference or phrase", responses=_LLM_ERRS)
def post_story_explain(body: ReaderExplainRequest, request: Request, drama_id: int = Path(ge=1)):
    engine, model = _require_reader_engine(request, body.engine, body.model)
    with _llm_slot(request):
        return reader_service.explain_reference(drama_id, body.phrase, body.up_to_line_idx,
                                                engine_name=engine, model=model)


@router.post("/dramas/{drama_id}/story/recap", dependencies=[require_permission("jobs.start")], response_model=ReaderRecap,
             summary="Recap what came before a page", responses=_LLM_ERRS)
def post_story_recap(body: ReaderRecapRequest, request: Request, drama_id: int = Path(ge=1)):
    engine, model = _require_reader_engine(request, body.engine, body.model)
    with _llm_slot(request):
        return reader_service.recap(drama_id, body.page, body.chapter_size,
                                    engine_name=engine, model=model)


@router.post("/dramas/{drama_id}/story/relationships", dependencies=[require_permission("jobs.start")], response_model=ReaderRelationshipMap,
             summary="Character relationship map (with Mermaid text)", responses=_LLM_ERRS)
def post_story_relationships(body: ReaderScopedLlmRequest, request: Request,
                             drama_id: int = Path(ge=1)):
    engine, model = _require_reader_engine(request, body.engine, body.model)
    with _llm_slot(request):
        return reader_service.relationship_map(drama_id, body.up_to_line_idx,
                                               engine_name=engine, model=model)


# --- universe wiki ---------------------------------------------------------------

@router.get("/dramas/{drama_id}/wiki", dependencies=[require_permission("library.read")], response_model=ReaderWikiList,
            summary="Wiki entries (hidden past up_to_line_idx; omitted = no spoiler limit)",
            responses=_READ_ERRS)
def get_wiki(drama_id: int = Path(ge=1),
             up_to_line_idx: Optional[int] = Query(None, ge=0),
             entry_type: Optional[str] = Query(None, max_length=40)):
    return reader_service.list_wiki(drama_id, up_to_line_idx, entry_type)


@router.post("/dramas/{drama_id}/wiki/update", dependencies=[require_permission("jobs.start")], response_model=ReaderWikiUpdateResult,
             summary="Extract wiki entries from the lines up to the boundary (LLM)",
             responses=_LLM_ERRS)
def post_wiki_update(body: ReaderWikiUpdateRequest, request: Request, drama_id: int = Path(ge=1)):
    engine, model = _require_reader_engine(request, body.engine, body.model)
    with _llm_slot(request):
        return reader_service.update_wiki(drama_id, body.up_to_line_idx,
                                          engine_name=engine, model=model,
                                          from_line_idx=body.from_line_idx)


@router.post("/dramas/{drama_id}/wiki/clear", dependencies=[require_permission("lines.edit")], response_model=ReaderWikiClearResult,
             summary="Delete every wiki entry for the drama (needs confirm=true)",
             responses=_READ_ERRS)
def post_wiki_clear(body: ReaderWikiClearRequest, drama_id: int = Path(ge=1)):
    return reader_service.clear_wiki(drama_id, confirm=body.confirm)


@router.get("/dramas/{drama_id}/wiki/export.md", dependencies=[require_permission("lines.read")],
            summary="The shown wiki entries as Markdown (download)",
            responses={200: {"content": {"text/markdown": {}}}, **_READ_ERRS})
def get_wiki_markdown(drama_id: int = Path(ge=1),
                      up_to_line_idx: Optional[int] = Query(None, ge=0),
                      entry_type: Optional[str] = Query(None, max_length=40)):
    out = reader_service.export_wiki_markdown(drama_id, up_to_line_idx, entry_type)
    return _download(out["content"], "text/markdown; charset=utf-8",
                     export_service.drama_disposition(drama_id, "universe wiki", "", "md"))


# --- Q&A -------------------------------------------------------------------------

@router.post("/dramas/{drama_id}/ask", dependencies=[require_permission("jobs.start")], response_model=ReaderAskAnswer,
             summary="One grounded Q&A turn (stateless; the client sends the history)",
             responses=_LLM_ERRS)
def post_ask(body: ReaderAskRequest, request: Request, drama_id: int = Path(ge=1)):
    engine, model = _require_reader_engine(request, body.engine, body.model)
    history = [t.model_dump() for t in body.chat_history]
    with _llm_slot(request):
        return reader_service.ask_about_drama(drama_id, body.question, history,
                                              engine_name=engine, model=model)
