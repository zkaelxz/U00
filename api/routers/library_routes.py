"""
api/routers/library_routes.py -- Library endpoints (reads, plus preset/voice-bank rename).

Every route here is a thin adapter: parse/validate the HTTP request,
call `services.library_service`, convert the result into the contract
in `api/schemas/`. No SQL, no filtering logic of its own -- that all
lives in the service, so every caller agrees on what a filter means.

Handlers are plain `def` (not `async def`) on purpose: `db.py` is
blocking `sqlite3`, and FastAPI runs a sync handler in its threadpool
instead of on the event loop.
"""

from typing import Any, List, Literal, Optional

from fastapi import APIRouter, File, Form, Path, Query, Request, UploadFile

from api.auth import local_only, require_permission
from api.schemas import (
    CaptureNoteList, DramaDetail, DramaListResponse, DramaSummary, LibraryCostResponse,
    LibraryContinueResponse, LibraryDashboard, LibraryRecap, LibraryFilterOptions, LibraryHistoryResponse, LibraryPreset, LibraryPresetsResponse,
    LibraryRecentResponse, LibraryRename, LibraryVoiceDetails, LibraryVoicePrivate, LibrarySearchResponse, LibrarySeriesResponse,
    LibraryVoice, LibraryVoiceBankResponse, error_responses)
from services import library_service, novel_files_service, recap_service, source_link_service, voice_clone_service

router = APIRouter(prefix="/api/library", tags=["library"])

_SUMMARY_FIELDS = tuple(f for f in DramaSummary.model_fields
                        if f not in ("custom_tags", "is_private", "owned_by_me", "made_by_me", "has_cover_art", "original_media", "line_count", "translated_count", "page_count",
                                    "pages_translated", "new_chapters", "followed", "read_percent", "unread_chapters"))
_DETAIL_FIELDS = tuple(f for f in DramaDetail.model_fields
                       if f not in ("custom_tags", "is_private", "owned_by_me", "made_by_me", "has_audio", "has_novel_reference",
                                    "has_cover_art", "original_media", "source_url", "keep_original", "series_glossary_only", "line_count", "translated_count", "page_count",
                                    "pages_translated", "new_chapters", "followed", "read_percent", "unread_chapters", "names_fixed"))


def _original_media(drama: dict) -> Literal["video", "audio"] | None:
    # Column checks only (no file stat), so a long Library list stays cheap; the Watch page confirms the file itself.
    if drama.get("source_video_filename") or drama.get("external_video_id"):
        return "video"
    return "audio" if drama.get("audio_filename") else None


def _to_summary(drama: dict) -> DramaSummary:
    # Only the Library list counts lines; a series or recent row has no counts and keeps the default.
    fields: dict[str, Any] = {f: drama.get(f) for f in _SUMMARY_FIELDS}
    return DramaSummary(**fields,
                        is_private=drama.get("sharing_private"),
                        owned_by_me=drama.get("sharing_owned"),
                        made_by_me=drama.get("sharing_made"),
                        has_cover_art=bool(drama.get("cover_art_filename")),
                       original_media=_original_media(drama),
                        line_count=drama.get("line_count") or 0,
                        translated_count=drama.get("translated_count") or 0,
                        page_count=drama.get("page_count") or 0,
                        pages_translated=drama.get("pages_translated") or 0,
                        new_chapters=drama.get("new_chapters") or 0,
                        followed=bool(drama.get("followed")),
                        read_percent=drama.get("read_percent") or 0,
                        unread_chapters=drama.get("unread_chapters") or 0,
                        custom_tags=library_service.split_custom_tags(drama))


def to_detail(drama: dict) -> DramaDetail:
    fields: dict[str, Any] = {f: drama.get(f) for f in _DETAIL_FIELDS}
    return DramaDetail(**fields,
                       names_fixed=drama.get("names_fixed") or 0,
                       custom_tags=library_service.split_custom_tags(drama),
                       # Never the query: a pasted download link can carry a token.
                       source_url=source_link_service.shown_link(drama) or None,
                       has_audio=bool(drama.get("audio_filename")),
                       has_novel_reference=novel_files_service.has_reference(drama["id"], drama),
                       has_cover_art=bool(drama.get("cover_art_filename")),
                       original_media=_original_media(drama),
                       keep_original=bool(drama.get("keep_original")),
                       series_glossary_only=library_service.is_own_glossary_series(drama.get("series_id")))


@router.get("/dramas", dependencies=[require_permission("library.read")], response_model=DramaListResponse,
            summary="List dramas in the library (the Library page's 'All dramas' list)",
            responses=error_responses(422))
def list_dramas(
        request: Request,
        search: str = Query("", max_length=200, description="Substring of a title, summary, author, studio, voice actor, tag or series name."),
        studio: str = Query("", max_length=200),
        author: str = Query("", max_length=200),
        voice_actor: str = Query("", max_length=200),
        status: str = Query("", max_length=50),
        source_language: str = Query("", max_length=10),
        media_type: str = Query("", max_length=50),
        quick_filter: Optional[str] = Query(
            None, description="One of: Favorite, On Hold, Plan to Translate."),
        reading_state: str = Query("", max_length=20, description="One of: not_started, reading, finished (this account's reading progress)."),
        tag: List[str] = Query([], description="Repeatable; a drama must carry every tag."),
        view: str = Query("", max_length=10, description="main: the Library's own list, without titles of series "
                          "hidden from it (a typed search still finds them); hidden: only those; empty: every title."),
        progress: bool = Query(True, description="False skips the per-title line counts "
                               "(line_count and translated_count come back 0) for a caller "
                               "that only needs names.")):
    dramas = library_service.list_library_dramas(
        search=search, studio=studio, author=author, voice_actor=voice_actor, status=status,
        source_language=source_language, media_type=media_type,
        quick_filter=quick_filter, custom_tags=tag, principal=request.state.principal,
        with_progress=progress, reading_state=reading_state, view=view)
    items = [_to_summary(d) for d in dramas]
    hidden = library_service.count_hidden_titles(principal=request.state.principal) if view else 0
    return DramaListResponse(items=items, count=len(items), hidden_count=hidden)


@router.get("/dramas/{drama_id}", dependencies=[require_permission("library.read")], response_model=DramaDetail, summary="One drama's details",
            responses=error_responses(404, 422))
def get_drama(drama_id: int = Path(ge=1)):
    return to_detail(library_service.get_library_drama(drama_id))


@router.get("/dramas/{drama_id}/capture-notes", dependencies=[require_permission("library.read")],
            response_model=CaptureNoteList, summary="The closing lines of the title's latest extension captures",
            responses=error_responses(404, 422))
def get_capture_notes(request: Request, drama_id: int = Path(ge=1)):
    return {"items": library_service.list_capture_notes(drama_id, principal=request.state.principal)}


_ERR = error_responses(422)
_ERR_WRITE = error_responses(404, 409, 422)


@router.get("/stats", dependencies=[require_permission("library.read")], response_model=LibraryDashboard, summary="Dashboard counts and spend")
def get_stats(request: Request):
    return library_service.get_library_dashboard(principal=request.state.principal)


@router.get("/recent", dependencies=[require_permission("library.read")], response_model=LibraryRecentResponse, responses=_ERR,
            summary="Recently active dramas")
def get_recent(request: Request, limit: int = Query(8, ge=1, le=50)):
    return {"items": library_service.list_recently_active(
        limit, principal=request.state.principal)}


@router.get("/costs", dependencies=[require_permission("library.read")], response_model=LibraryCostResponse, summary="Cost breakdown by drama")
def get_costs(request: Request):
    return {"items": library_service.list_cost_by_drama(principal=request.state.principal)}


@router.get("/series", dependencies=[require_permission("library.read")], response_model=LibrarySeriesResponse,
            summary="Series that contain two or more dramas (include_single: one-title series too)")
def get_series(request: Request, include_single: bool = Query(False)):
    return {"items": library_service.list_series_with_dramas(
        principal=request.state.principal, include_single=include_single)}


@router.get("/search", dependencies=[require_permission("library.read", "lines.read")], response_model=LibrarySearchResponse, responses=_ERR,
            summary="Search line text across every drama")
def search(request: Request, q: str = Query(min_length=1, max_length=200),
           limit: int = Query(50, ge=1, le=100)):
    return library_service.search_lines(q, limit, principal=request.state.principal)


@router.get("/history", dependencies=[require_permission("library.read")], response_model=LibraryHistoryResponse, responses=_ERR,
            summary="Reading history (this account)")
def get_history(request: Request, limit: int = Query(25, ge=1, le=100)):
    return {"items": library_service.list_history(limit, principal=request.state.principal)}


@router.get("/continue", dependencies=[require_permission("library.read")], response_model=LibraryContinueResponse,
            responses=_ERR, summary="Continue reading: partly-read dramas, most recent first")
def get_continue(request: Request, limit: int = Query(8, ge=1, le=50)):
    return {"items": library_service.list_continue_reading(limit, principal=request.state.principal)}


@router.get("/recap", dependencies=[require_permission("library.read")], response_model=LibraryRecap, responses=_ERR,
            summary="This account's month: titles read and finished, chapters read, moments saved")
def get_recap(request: Request, month: Optional[str] = Query(None, max_length=7)):
    return recap_service.get_recap(month, principal=request.state.principal)


@router.get("/filter-options", dependencies=[require_permission("library.read")], response_model=LibraryFilterOptions,
            summary="Studios, authors, voice actors and custom tags in use (the list filters' choices)")
def get_filter_options(request: Request):
    return library_service.get_filter_options(principal=request.state.principal)


@router.get("/presets", dependencies=[require_permission("library.read")], response_model=LibraryPresetsResponse, summary="Saved presets")
def get_presets():
    return {"items": library_service.list_presets()}


@router.post("/presets/{preset_id}/rename", dependencies=[require_permission("admin.library")], response_model=LibraryPreset,
             responses=_ERR_WRITE, summary="Rename a preset")
def rename_preset(body: LibraryRename, preset_id: int = Path(ge=1, le=2**31 - 1)):
    return library_service.rename_preset(preset_id, body.name)


@router.get("/voice-bank", dependencies=[require_permission("library.read")], response_model=LibraryVoiceBankResponse,
            summary="Voice bank entries (no file paths)")
def get_voice_bank(request: Request):
    return {"items": library_service.list_voice_bank(principal=request.state.principal)}


@router.post("/voice-bank", dependencies=[local_only()], response_model=LibraryVoice,
             responses=error_responses(409, 422, 503),
             summary="Add a voice to the bank from an uploaded clip")
def add_voice(file: UploadFile = File(...), name: str = Form(..., min_length=1, max_length=100),
              ref_text: str = Form("", max_length=5000), clone_engine: Optional[str] = Form(None, max_length=50),
              language: Optional[str] = Form(None, max_length=10), notes: str = Form("", max_length=1000)):
    return voice_clone_service.upload_to_voice_bank(
        name, file.filename, file.file, ref_text=ref_text, clone_engine=clone_engine,
        language=language, notes=notes)


@router.post("/voice-bank/{entry_id}/rename", dependencies=[require_permission("admin.library")], response_model=LibraryVoice,
             responses=_ERR_WRITE, summary="Rename a voice bank entry")
def rename_voice(body: LibraryRename, request: Request, entry_id: int = Path(ge=1, le=2**31 - 1)):
    return library_service.rename_voice_bank_entry(entry_id, body.name, principal=request.state.principal)


@router.post("/voice-bank/{entry_id}/private", dependencies=[require_permission("admin.library")],
             response_model=LibraryVoice, responses=_ERR_WRITE,
             summary="Hide a voice bank entry from members, or show it again")
def set_voice_private(body: LibraryVoicePrivate, request: Request, entry_id: int = Path(ge=1, le=2**31 - 1)):
    return library_service.set_voice_bank_private(entry_id, body.private, principal=request.state.principal)


@router.post("/voice-bank/{entry_id}/details", dependencies=[require_permission("admin.library")],
             response_model=LibraryVoice, responses=_ERR_WRITE,
             summary="Edit a voice bank entry's notes, transcript and language")
def edit_voice_details(body: LibraryVoiceDetails, request: Request, entry_id: int = Path(ge=1, le=2**31 - 1)):
    return library_service.update_voice_bank_details(entry_id, body.notes, body.ref_text, body.language,
                                                     principal=request.state.principal)


@router.post("/voice-bank/{entry_id}/clip", dependencies=[local_only()], response_model=LibraryVoice,
             responses=error_responses(404, 422, 503), summary="Replace a voice bank entry's clip")
def replace_voice_clip(request: Request, file: UploadFile = File(...), entry_id: int = Path(ge=1, le=2**31 - 1)):
    return voice_clone_service.replace_voice_bank_clip(entry_id, file.filename, file.file, principal=request.state.principal)
