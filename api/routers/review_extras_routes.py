"""
api/routers/review_extras_routes.py -- the Review stage's optional extras
(merge short adjacent lines (read-only preview,
then apply with a stale-id/stale-plan guard and a history snapshot), learn my
style (one synchronous LLM call; paid-engine gate and the shared LLM slot;
reset is PC-only),
SenseVoice audio tags (a job plus the side-by-side rows) and a burned-subtitle
preview clip around one line (a job, then Range playback of the fixed-name
clip). Thin wrapper over services/review_extras_service.py.
"""

from typing import Optional

from fastapi import APIRouter, Path, Query, Request
from fastapi.responses import FileResponse

from api.auth import (is_at_pc, is_auth_enabled, is_local_request, local_only,
                      require_engines_allowed, require_permission)
from api.llm_slots import llm_slot
from api.schemas import (BurnPreviewInfo, BurnPreviewStart, BurnPreviewStarted, EnCleanupApply,
                         EnCleanupPreview, EnCleanupResult, ErrorResponse,
                         MergeShortApply, MergeShortPreview, MergeShortResult, SenseVoiceStarted,
                         SenseVoiceTags, StyleApplyRequest, StyleLearnRequest, StyleResetRequest,
                         StyleRestoreRequest, StyleState, error_responses)
from services import model_readiness_service
from services import review_extras_service as svc
from lib.errors import ForbiddenError, InvalidInputError
from lib.storage_errors import require_readable

router = APIRouter(prefix="/api/review-extras", tags=["review-extras"])

_R = error_responses(400, 404, 409, 422, 503)


# --- Merge short adjacent lines ---------------------------------------

@router.get("/dramas/{drama_id}/merge-short/preview", dependencies=[require_permission("lines.read")],
            response_model=MergeShortPreview,
            summary="Preview merging short adjacent lines (read-only)", responses=_R)
def get_merge_short_preview(drama_id: int = Path(ge=1),
                            min_duration: Optional[float] = Query(None, ge=0.1, le=10),
                            max_gap: Optional[float] = Query(None, ge=0, le=5),
                            max_chars: Optional[int] = Query(None, ge=10, le=500)):
    return svc.preview_merge_short(drama_id, min_duration, max_gap, max_chars)


@router.post("/dramas/{drama_id}/merge-short/apply", dependencies=[require_permission("lines.edit", "lines.read")],
             response_model=MergeShortResult,
             summary="Merge short adjacent lines as previewed (snapshot first)", responses=_R)
def post_merge_short_apply(body: MergeShortApply, drama_id: int = Path(ge=1)):
    return svc.apply_merge_short(drama_id, body.expected_line_ids, body.expected_groups,
                                 body.min_duration, body.max_gap, body.max_chars)


# --- English cleanup: deterministic fix of common errors ----------------------

@router.get("/dramas/{drama_id}/en-cleanup/preview", dependencies=[require_permission("lines.read")],
            response_model=EnCleanupPreview,
            summary="Preview the English cleanup (read-only, no AI)", responses=_R)
def get_en_cleanup_preview(drama_id: int = Path(ge=1)):
    return svc.preview_en_cleanup(drama_id)


@router.post("/dramas/{drama_id}/en-cleanup/apply", dependencies=[require_permission("lines.edit")],
             response_model=EnCleanupResult,
             summary="Apply the previewed English cleanup (snapshot first)", responses=_R)
def post_en_cleanup_apply(body: EnCleanupApply, drama_id: int = Path(ge=1)):
    return svc.apply_en_cleanup(drama_id, body.expected_plan_hash)


# --- Learn my style -----------------------------------------------------

def _global_style_pc_only(request: Request, drama_id: int) -> None:
    """A drama with no series uses the library-wide learned profile, which
    shapes every drama's future translate prompts: learning or pausing it
    is PC-only (docs/remote-access-decision.md). A series profile stays
    with the route's own permission."""
    if (is_auth_enabled(request.app) and not is_local_request(request)
            and svc.style_scope_is_global(drama_id)):
        raise ForbiddenError("Changing the library-wide learned style is only allowed at the PC.")


@router.get("/dramas/{drama_id}/style", dependencies=[require_permission("review.use")],
            response_model=StyleState, summary="The learned style profile for this drama's scope",
            responses=error_responses(404))
def get_style(request: Request, drama_id: int = Path(ge=1)):
    return svc.get_style(drama_id, principal=request.state.principal)


@router.post("/dramas/{drama_id}/style/learn", dependencies=[require_permission("jobs.start")],
             response_model=StyleState,
             summary="Learn style preferences from recorded edits (one LLM call)",
             responses=error_responses(400, 404, 409, 422, 503, 403, 429))
def post_style_learn(body: StyleLearnRequest, request: Request, drama_id: int = Path(ge=1)):
    _global_style_pc_only(request, drama_id)
    require_engines_allowed(request, body.engine, model=body.model)
    with llm_slot(request):
        return svc.learn_style(drama_id, body.engine, body.model, body.gemini_free_tier,
                               principal=request.state.principal)


@router.post("/dramas/{drama_id}/style/apply", dependencies=[require_permission("lines.edit")],
             response_model=StyleState,
             summary="Turn the learned profile on or off for future translations",
             responses=error_responses(400, 404, 409, 422, 503, 403))
def post_style_apply(body: StyleApplyRequest, request: Request, drama_id: int = Path(ge=1)):
    _global_style_pc_only(request, drama_id)
    return svc.set_style_applied(drama_id, body.apply, principal=request.state.principal)


# PC-only: irreversibly wipes a series-wide or library-wide learned profile
# (deletes are PC-only, docs/remote-access-decision.md).
@router.post("/dramas/{drama_id}/style/reset", dependencies=[local_only()],
             response_model=StyleState, summary="Forget the learned profile (confirm=true; PC only)",
             responses=error_responses(400, 404, 409, 422, 503, 403))
def post_style_reset(body: StyleResetRequest, request: Request, drama_id: int = Path(ge=1)):
    if body.confirm is not True:
        raise InvalidInputError("Resetting the learned style needs confirm=true.")
    return svc.reset_style(drama_id, principal=request.state.principal)


# PC-only: undoes a learn or reset (the profile it replaces stays in the
# history), library-wide or series-wide.
@router.post("/dramas/{drama_id}/style/restore", dependencies=[local_only()],
             response_model=StyleState,
             summary="Restore an earlier learned profile (index 0 = the last replaced; PC only)",
             responses=error_responses(400, 404, 409, 422, 503, 403))
def post_style_restore(body: StyleRestoreRequest, request: Request, drama_id: int = Path(ge=1)):
    return svc.restore_style(drama_id, body.index, principal=request.state.principal)


# --- SenseVoice audio tags ---------------------------------------------

@router.post("/dramas/{drama_id}/sensevoice", dependencies=[require_permission("jobs.start")],
             response_model=SenseVoiceStarted,
             summary="Start SenseVoice emotion/sound tagging (poll /api/jobs/{job_id})",
             responses=_R)
def post_sensevoice(request: Request, drama_id: int = Path(ge=1)):
    model_readiness_service.require_ready(is_at_pc(request), model_readiness_service.for_sensevoice)
    return svc.start_sensevoice(drama_id)


@router.get("/dramas/{drama_id}/sensevoice", dependencies=[require_permission("lines.read")],
            response_model=SenseVoiceTags,
            summary="Text-based vs audio tags per line, side by side",
            responses=error_responses(404))
def get_sensevoice(drama_id: int = Path(ge=1)):
    return svc.get_sensevoice(drama_id)


# --- Burned-subtitle preview clip --------------------------------------

@router.post("/dramas/{drama_id}/burn-preview", dependencies=[require_permission("jobs.start")],
             response_model=BurnPreviewStarted,
             summary="Render a short burned-subtitle clip around one line (a job)",
             responses=_R)
def post_burn_preview(body: BurnPreviewStart, drama_id: int = Path(ge=1)):
    style = body.style.model_dump(exclude_unset=True) if body.style is not None else None
    return svc.start_burn_preview(
        drama_id, body.line_id, body.pad_seconds, body.preset, style=style,
        speaker_colors=body.speaker_colors, per_speaker_colors=body.per_speaker_colors,
        wrap_chars_en=body.wrap_chars_en, wrap_chars_source=body.wrap_chars_source,
        ear_placement=body.ear_placement, field=body.field, reading_line=body.reading_line,
        karaoke=body.karaoke, include_notes=body.include_notes,
        notes_as_separate_line=body.notes_as_separate_line, sound_captions=body.sound_captions)


@router.get("/dramas/{drama_id}/burn-preview/info", dependencies=[require_permission("lines.read")],
            response_model=BurnPreviewInfo,
            summary="Whether a preview clip exists (and for which line), presets, limits",
            responses=error_responses(404))
def get_burn_preview_info(drama_id: int = Path(ge=1)):
    return svc.get_burn_preview_info(drama_id)


@router.get("/dramas/{drama_id}/burn-preview/clip", dependencies=[require_permission("media.stream")],
            summary="Stream the rendered preview clip with HTTP Range support",
            responses={200: {"content": {"video/mp4": {}}}, 206: {"content": {"video/mp4": {}}},
                       404: {"model": ErrorResponse},
                       416: {"description": "Range not satisfiable"}})
def get_burn_preview_clip(drama_id: int = Path(ge=1)):
    path = svc.preview_clip_path(drama_id)
    require_readable(path)
    # FileResponse streams in chunks and implements Range (206/416); generic name.
    return FileResponse(path, media_type="video/mp4", filename=f"drama_{drama_id}_preview.mp4",
                        content_disposition_type="inline",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})
