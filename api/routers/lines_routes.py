"""
api/routers/lines_routes.py -- the Review stage's per-line WRITES for one
drama: partial line edit (with compare-and-set on the
client's old values), set lines' spoken language, mark checked, mark wrong or mixed, dismiss flag, keep English
on source-changed lines, find-and-replace apply, translation-memory
accept, and translation-note add/delete.

Lines are addressed by permanent line id, never by position, and every write
is field-scoped (never a full line-list sync). Writes are POSTs; a note delete
is a DELETE with no confirm.

Auto-shorten overlong lines calls an LLM, so besides
`lines.edit` the handler runs `require_engines_allowed` on the engine the
call will use (the named one, else the drama's own) and takes an LLM
slot; it writes only `en` (compare-and-set per line) after a line_history
snapshot, needs confirm=true and is refused (409) while a job runs for the
drama (services/line_tools_service.py).
"""

from fastapi import APIRouter, Path, Request
from api.auth import engine_for_caller, require_engines_allowed, require_permission
from api.llm_slots import llm_slot
from api.schemas import (LinesAcceptTmRequest, LinesFindReplaceApplyRequest,
                         LinesFindReplaceApplyResult, LinesKeepEnglishRequest,
                         LinesEpisodeReviewedResult, LinesFeedbackRequest, LinesKeepEnglishResult, LinesMarkRequest,
                         LinesNote, LinesNoteCreate,
                         LinesNoteDeleteResult, LinesPatchRequest, LinesReviewedRequest, LinesSetLangRequest,
                         LinesSetLangResult, LinesShortenRequest, LinesShortenResult,
                         ReviewLinesLine, error_responses)
from services import line_ai_service, line_tools_service, lines_service, source_change_service

router = APIRouter(prefix="/api/lines", tags=["lines"])

_404_422 = error_responses(404, 422)
_404_409_422 = error_responses(404, 422, 409)


@router.post("/dramas/{drama_id}/lines/{line_id}", dependencies=[require_permission("lines.edit", "lines.read")], response_model=ReviewLinesLine,
             summary="Edit some fields of one line (409 if `expected` old values differ)",
             responses=_404_409_422)
def post_patch_line(body: LinesPatchRequest, drama_id: int = Path(ge=1), line_id: int = Path(ge=1)):
    return lines_service.patch_line(drama_id, line_id, **body.model_dump(exclude_unset=True))


@router.post("/dramas/{drama_id}/lines/{line_id}/reviewed", dependencies=[require_permission("lines.edit", "lines.read")], response_model=ReviewLinesLine,
             summary="Mark one line's translation checked, or unchecked (409 if `expected_en` differs)",
             responses=_404_409_422)
def post_set_reviewed(body: LinesReviewedRequest, drama_id: int = Path(ge=1), line_id: int = Path(ge=1)):
    return lines_service.set_reviewed(drama_id, line_id, body.reviewed, body.expected_en)


@router.post("/dramas/{drama_id}/lines/{line_id}/mark", dependencies=[require_permission("lines.edit", "lines.read")], response_model=ReviewLinesLine,
             summary="Mark one line's translation wrong or mixed, or clear its mark (409 if `expected_en` differs)",
             responses=_404_409_422)
def post_set_mark(body: LinesMarkRequest, drama_id: int = Path(ge=1), line_id: int = Path(ge=1)):
    return lines_service.set_mark(drama_id, line_id, body.mark, body.expected_en)


@router.post("/dramas/{drama_id}/lines/{line_id}/feedback", dependencies=[require_permission("lines.edit", "lines.read")], response_model=ReviewLinesLine,
             summary="Thumbs-down on one line: marks it wrong and keeps an optional better wording for the learned style (409 if `expected_en` differs)",
             responses=_404_409_422)
def post_line_feedback(body: LinesFeedbackRequest, drama_id: int = Path(ge=1), line_id: int = Path(ge=1)):
    return lines_service.give_feedback(drama_id, line_id, body.expected_en, body.better)


@router.post("/dramas/{drama_id}/mark-reviewed", dependencies=[require_permission("lines.edit")],
             response_model=LinesEpisodeReviewedResult,
             summary="Mark the episode's untouched translated lines reviewed and remember them in translation memory",
             responses=_404_422)
def post_mark_episode_reviewed(drama_id: int = Path(ge=1)):
    return lines_service.mark_episode_reviewed(drama_id)


@router.post("/dramas/{drama_id}/lines/{line_id}/dismiss-flag", dependencies=[require_permission("lines.edit", "lines.read")], response_model=ReviewLinesLine,
             summary="Clear one line's flag and flag note", responses=_404_422)
def post_dismiss_flag(drama_id: int = Path(ge=1), line_id: int = Path(ge=1)):
    return lines_service.dismiss_flag(drama_id, line_id)


@router.post("/dramas/{drama_id}/source-changed/keep-english", dependencies=[require_permission("lines.edit")],
             response_model=LinesKeepEnglishResult,
             summary="Keep the English of lines whose source changed (clears their flag)",
             responses=_404_422)
def post_keep_english(body: LinesKeepEnglishRequest, drama_id: int = Path(ge=1)):
    return source_change_service.keep_english(drama_id, body.line_ids)


@router.post("/dramas/{drama_id}/set-language", dependencies=[require_permission("lines.edit")], response_model=LinesSetLangResult,
             summary="Set the spoken language of the given lines, or of one speaker's lines",
             responses=_404_422)
def post_set_language(body: LinesSetLangRequest, drama_id: int = Path(ge=1)):
    return lines_service.set_lines_lang(drama_id, body.lang, line_ids=body.line_ids,
                                        speaker=body.speaker)


@router.post("/dramas/{drama_id}/find-replace/apply", dependencies=[require_permission("lines.edit")], response_model=LinesFindReplaceApplyResult,
             summary="Apply previewed find-and-replace matches; stale ones are skipped",
             responses=_404_422)
def post_find_replace_apply(body: LinesFindReplaceApplyRequest, drama_id: int = Path(ge=1)):
    return lines_service.apply_find_replace(drama_id, [m.model_dump() for m in body.matches],
                                            history_id=body.history_id)


@router.post("/dramas/{drama_id}/lines/{line_id}/accept-tm", dependencies=[require_permission("lines.edit", "lines.read")], response_model=ReviewLinesLine,
             summary="Accept a translation-memory suggestion for one line (409 if its English changed)",
             responses=_404_409_422)
def post_accept_tm(body: LinesAcceptTmRequest, drama_id: int = Path(ge=1),
                   line_id: int = Path(ge=1)):
    return lines_service.accept_tm_suggestion(drama_id, line_id, body.entry_id, body.expected_en)


@router.post("/dramas/{drama_id}/notes", dependencies=[require_permission("lines.edit")], response_model=LinesNote,
             summary="Add (or update, for the same line+term) a translation note",
             responses=_404_422)
def post_add_note(body: LinesNoteCreate, drama_id: int = Path(ge=1)):
    return lines_service.add_note(drama_id, body.line_id, body.term, body.note_type, body.note)


@router.delete("/dramas/{drama_id}/notes/{note_id}", dependencies=[require_permission("lines.edit")], response_model=LinesNoteDeleteResult,
               summary="Delete one translation note (no confirm, as in the tab)",
               responses=error_responses(404))
def delete_note(drama_id: int = Path(ge=1), note_id: int = Path(ge=1)):
    return lines_service.delete_note(drama_id, note_id)


@router.post("/dramas/{drama_id}/shorten-overlong", dependencies=[require_permission("lines.edit", "lines.read")],
             response_model=LinesShortenResult,
             summary="Rewrite lines too long for their time slot more concisely (LLM)",
             responses=error_responses(404, 422, 409, 403, 429, 503))
def post_shorten_overlong(body: LinesShortenRequest, request: Request, drama_id: int = Path(ge=1)):
    engine, model = engine_for_caller(
        request, body.engine, line_ai_service.tool_engine_name(drama_id, body.engine), body.model)
    require_engines_allowed(request, engine, model=model)
    with llm_slot(request):
        return line_tools_service.shorten_overlong(drama_id, body.line_ids, engine,
                                                   model, body.gemini_free_tier,
                                                   confirm=body.confirm)
