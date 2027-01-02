"""
api/routers/series_routes.py -- the Series page, over
services/series_service.py.

    GET  /api/series                                    library.read  every visible series
    GET  /api/series/{series_id}                        library.read  titles and counts
    GET  /api/series/tidy                               PC only       one-title series that could be tidied
    POST /api/series/tidy                               PC only       tidy the ticked ones, library copy first
    POST /api/series/{series_id}/rename                 lines.edit    editable series
    POST /api/series/{series_id}/speaker-mode           lines.edit    editable series
    POST /api/series/{series_id}/streamer               lines.edit    editable series; empty clears
    GET  /api/series/{series_id}/delete-preview         library.read  owner or admin
    POST /api/series/{series_id}/delete                 PC only       owner or admin
    GET  /api/series/{series_id}/copy-terms-preview     library.read  editable series
    GET  /api/series/{series_id}/consistency-report     lines.read    read-only, titles you may see
    POST /api/series/{series_id}/copy-terms             lines.edit    editable series
    GET  /api/series/{series_id}/shared-glossary        library.read  group and effective glossary
    POST /api/series/{series_id}/shared-glossary        lines.edit    editable series; join or leave
    GET  /api/series/{series_id}/defaults               library.read  default title settings
    POST /api/series/{series_id}/defaults               lines.edit    editable series
    GET  /api/series/{series_id}/defaults/apply-preview library.read  editable series
    POST /api/series/{series_id}/defaults/apply         lines.edit    editable series
    GET  /api/series/{series_id}/auto-run               library.read  auto-pipeline state and spend
    POST /api/series/{series_id}/auto-run/on            jobs.start    editable series; ceiling required
    POST /api/series/{series_id}/auto-run/off           jobs.start    editable series
    POST /api/series/{series_id}/auto-run/ceiling       jobs.start    editable series; its starter or the PC
    POST /api/series/{series_id}/auto-run/continue      jobs.start    editable series; its starter or the PC

`require_permission`'s path guard answers 404 for a `{series_id}` the
caller can't see (and, for a POST, 403 for one they may not change); the
service checks the source series of a copy, which comes in the query or
body. Delete is PC only, like every other delete.
"""

from typing import Any, Literal

from fastapi import APIRouter, Path, Query, Request, Response

from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from api.auth import is_at_pc, local_only, require_permission
from api.schemas import (SeriesAutoRunCeiling, SeriesAutoRunOn, SeriesAutoRunState, SeriesCopyTermsPreview, SeriesCopyTermsRequest,
                         SeriesConsistencyReport, SeriesCopyTermsResult, SeriesDefaults, SeriesDefaultsApplyRequest,
                         SeriesDefaultsApplyResult, SeriesDefaultsPreview, SeriesDefaultsUpdate,
                         SeriesDeletePreview, SeriesDeleteRequest, SeriesDeleteResult,
                         SeriesListResponse, SeriesPage, SeriesRenameRequest, SeriesRenameResult,
                         SeriesSharedGlossary, SeriesSharedGlossaryRequest, SeriesTidyPreview, SeriesTidyRequest, SeriesTidyResult,
                         SeriesSpeakerModeRequest, SeriesSpeakerModeResult,
                         SeriesStreamerRequest, SeriesStreamerResult, SeriesHiddenRequest, SeriesHiddenResult,
                         SeriesTmxImportRequest, SeriesTmxImportResult, error_responses)
from lib.capped_request import BodyTooLarge, capped, check_content_length
from lib.errors import InvalidInputError
from services import series_auto_service
from services import series_consistency_service
from services import series_defaults_service as defaults_svc
from services import series_service as svc
from services import series_tidy_service
from services import shared_glossary_service
from services import tm_service

router = APIRouter(prefix="/api/series", tags=["series"])

_ERRS = error_responses(403, 404, 409, 422)
# error_responses is untyped, so a route's own `responses` literal is annotated to satisfy the type checker.
_TMX_ERRS: dict[int | str, dict[str, Any]] = {**_ERRS}
_MAX_ID = 2**31 - 1


def _id():
    return Path(ge=1, le=_MAX_ID)


@router.get("", dependencies=[require_permission("library.read")],
            response_model=SeriesListResponse,
            summary="Every series the caller can see, with title and term counts")
def list_series(request: Request):
    return {"items": svc.list_series(principal=request.state.principal)}


@router.get("/tidy", dependencies=[local_only()], response_model=SeriesTidyPreview,
            summary="One-title series named after their title that could be tidied (PC only)")
def tidy_preview():
    return series_tidy_service.preview()


@router.post("/tidy", dependencies=[local_only()], response_model=SeriesTidyResult, responses=_ERRS,
             summary="Tidy the ticked one-title series after saving a library copy (PC only)")
def tidy_apply(body: SeriesTidyRequest, request: Request):
    return series_tidy_service.apply(request.state.principal, body.series_ids)


@router.get("/{series_id}", dependencies=[require_permission("library.read")],
            response_model=SeriesPage, responses=_ERRS,
            summary="A series' titles (media type, line count) and glossary/people counts")
def get_series(request: Request, series_id: int = _id()):
    return svc.get_series_page(request.state.principal, series_id)


@router.get("/{series_id}/consistency-report", dependencies=[require_permission("lines.read")],
            response_model=SeriesConsistencyReport, responses=_ERRS,
            summary="Every English rendering of each glossary term across the series' titles (read-only)")
def get_consistency_report(request: Request, series_id: int = _id()):
    return series_consistency_service.build_report(request.state.principal, series_id)


@router.post("/{series_id}/rename", dependencies=[require_permission("lines.edit")],
             response_model=SeriesRenameResult, responses=_ERRS,
             summary="Rename a series (409 if another series has that name, ignoring case)")
def rename_series(body: SeriesRenameRequest, request: Request, series_id: int = _id()):
    return svc.rename_series(request.state.principal, series_id, body.name)


@router.post("/{series_id}/speaker-mode", dependencies=[require_permission("lines.edit")],
             response_model=SeriesSpeakerModeResult, responses=_ERRS,
             summary="Set how speaker detection treats the series (auto or solo)")
def set_speaker_mode(body: SeriesSpeakerModeRequest, request: Request, series_id: int = _id()):
    return svc.set_speaker_mode(request.state.principal, series_id, body.mode)


@router.post("/{series_id}/streamer", dependencies=[require_permission("lines.edit")],
             response_model=SeriesStreamerResult, responses=_ERRS,
             summary="File a series under a streamer in the Library (empty name clears it)")
def set_streamer(body: SeriesStreamerRequest, request: Request, series_id: int = _id()):
    return svc.set_streamer(request.state.principal, series_id, body.streamer)


@router.post("/{series_id}/hidden", dependencies=[require_permission("lines.edit")],
             response_model=SeriesHiddenResult, responses=_ERRS,
             summary="Keep a series' titles out of the main Library, or put them back")
def set_hidden(body: SeriesHiddenRequest, request: Request, series_id: int = _id()):
    return svc.set_hidden(request.state.principal, series_id, body.hidden)


@router.get("/{series_id}/delete-preview", dependencies=[require_permission("library.read")],
            response_model=SeriesDeletePreview, responses=_ERRS,
            summary="What deleting a series would delete and keep (its owner or an admin)")
def delete_preview(request: Request, series_id: int = _id()):
    return svc.delete_preview(request.state.principal, series_id)


@router.post("/{series_id}/delete", dependencies=[local_only()],
             response_model=SeriesDeleteResult, responses=_ERRS,
             summary="Delete a series; its titles are kept as No series (confirm=true, "
                     "confirm_text=DELETE unless empty; 409 while a job runs)")
def delete_series(body: SeriesDeleteRequest, request: Request, series_id: int = _id()):
    return svc.delete_series(request.state.principal, series_id, confirm=body.confirm,
                             confirm_text=body.confirm_text)


@router.get("/{series_id}/copy-terms-preview", dependencies=[require_permission("library.read")],
            response_model=SeriesCopyTermsPreview, responses=_ERRS,
            summary="How many glossary terms copying from another series would add or skip")
def copy_terms_preview(request: Request, series_id: int = _id(),
                       source_series_id: int = Query(ge=1, le=_MAX_ID)):
    return svc.copy_terms_preview(request.state.principal, series_id, source_series_id)


@router.post("/{series_id}/copy-terms", dependencies=[require_permission("lines.edit")],
             response_model=SeriesCopyTermsResult, responses=_ERRS,
             summary="Copy another series' glossary terms in; terms already there are skipped")
def copy_terms(body: SeriesCopyTermsRequest, request: Request, series_id: int = _id()):
    return svc.copy_terms(request.state.principal, series_id, body.source_series_id)


@router.get("/{series_id}/shared-glossary", dependencies=[require_permission("library.read")],
            response_model=SeriesSharedGlossary, responses=_ERRS,
            summary="The series' shared glossary group and its effective glossary, each term with its origin")
def get_shared_glossary(request: Request, series_id: int = _id()):
    return shared_glossary_service.series_view(request.state.principal, series_id)


@router.post("/{series_id}/shared-glossary", dependencies=[require_permission("lines.edit")],
             response_model=SeriesSharedGlossary, responses=_ERRS,
             summary="Join a shared glossary group (group_id), or leave it (null); own terms are kept")
def set_shared_glossary(body: SeriesSharedGlossaryRequest, request: Request, series_id: int = _id()):
    return shared_glossary_service.set_series_group(request.state.principal, series_id, body.group_id)


@router.get("/{series_id}/defaults", dependencies=[require_permission("library.read")],
            response_model=SeriesDefaults, responses=_ERRS,
            summary="A series' default title settings and the settings that can be set")
def get_defaults(request: Request, series_id: int = _id()):
    return defaults_svc.get_defaults(request.state.principal, series_id)


@router.post("/{series_id}/defaults", dependencies=[require_permission("lines.edit")],
             response_model=SeriesDefaults, responses=_ERRS,
             summary="Replace a series' default title settings ({} clears them)")
def set_defaults(body: SeriesDefaultsUpdate, request: Request, series_id: int = _id()):
    return defaults_svc.set_defaults(request.state.principal, series_id, body.settings)


@router.get("/{series_id}/defaults/apply-preview", dependencies=[require_permission("library.read")],
            response_model=SeriesDefaultsPreview, responses=_ERRS,
            summary="Which titles and settings applying the defaults would change")
def apply_defaults_preview(request: Request, series_id: int = _id(),
                           mode: str = Query("fill", pattern="^(fill|overwrite)$")):
    return defaults_svc.apply_preview(request.state.principal, series_id, mode)


@router.post("/{series_id}/defaults/apply", dependencies=[require_permission("lines.edit")],
             response_model=SeriesDefaultsApplyResult, responses=_ERRS,
             summary="Apply the defaults to every title in the series (409 while a job runs)")
def apply_defaults(body: SeriesDefaultsApplyRequest, request: Request, series_id: int = _id()):
    return defaults_svc.apply_defaults(request.state.principal, series_id, body.mode)


@router.get("/{series_id}/translation-memory.tmx", dependencies=[require_permission("lines.read")],
            responses={200: {"content": {"application/x-tmx+xml": {}}}, **_TMX_ERRS},
            summary="Download the series' translation memory as a TMX file")
def export_tmx(request: Request, series_id: int = _id(),
               source_language: Literal["zh", "ja", "ko"] = Query("zh")):
    text = tm_service.export_tmx(request.state.principal, series_id, source_language)
    return Response(content=text, media_type="application/x-tmx+xml",
                    headers={"Content-Disposition": f'attachment; filename="series-{series_id}-memory.tmx"'})


# The body is JSON, so each TMX character can take up to six bytes once escaped; the cap is that for the 5 MB text limit plus the wrapper.
_TMX_BODY_CAP = 6 * 5_000_000 + 4096
_TMX_TOO_LARGE = "This TMX file is too large."
_TMX_BODY = {"requestBody": {"required": True, "content": {"application/json": {"schema": {
    "type": "object", "required": ["tmx"], "additionalProperties": False,
    "properties": {"tmx": {"type": "string", "description": "The TMX file's text."}}}}}}}


@router.post("/{series_id}/translation-memory/import", dependencies=[require_permission("lines.edit")],
             response_model=SeriesTmxImportResult, responses=_TMX_ERRS, openapi_extra=_TMX_BODY,
             summary="Add translation-memory pairs from a TMX file; sources already stored are kept")
async def import_tmx(request: Request, series_id: int = _id()):
    # Read here, not as a typed body, so the size is checked before any of it is read.
    check_content_length(request, _TMX_BODY_CAP, "the file", _TMX_TOO_LARGE)
    try:
        raw = await capped(request, _TMX_BODY_CAP).body()
    except BodyTooLarge:
        raise StarletteHTTPException(413, _TMX_TOO_LARGE) from None
    try:
        body = SeriesTmxImportRequest.model_validate_json(raw)
    except ValidationError:
        raise InvalidInputError("Send a JSON object with a tmx text.") from None
    return await run_in_threadpool(tm_service.import_tmx, request.state.principal, series_id, body.tmx)


@router.get("/{series_id}/auto-run", dependencies=[require_permission("library.read")],
            response_model=SeriesAutoRunState, responses=_ERRS,
            summary="Whether new episodes run on their own, what they may spend and why it is waiting")
def get_auto_run(request: Request, series_id: int = _id()):
    return series_auto_service.get_state(request.state.principal, series_id)


@router.post("/{series_id}/auto-run/on", dependencies=[require_permission("jobs.start")],
             response_model=SeriesAutoRunState, responses=_ERRS,
             summary="Run each new episode through the queue as the caller, inside a spending ceiling")
def auto_run_on(body: SeriesAutoRunOn, request: Request, series_id: int = _id()):
    return series_auto_service.switch_on(request.state.principal, series_id, body.ceiling_usd,
                                         is_at_pc(request))


@router.post("/{series_id}/auto-run/off", dependencies=[require_permission("jobs.start")],
             response_model=SeriesAutoRunState, responses=_ERRS,
             summary="Stop queueing episodes and withdraw the ones that have not started")
def auto_run_off(request: Request, series_id: int = _id()):
    return series_auto_service.switch_off(request.state.principal, series_id)


@router.post("/{series_id}/auto-run/ceiling", dependencies=[require_permission("jobs.start")],
             response_model=SeriesAutoRunState, responses=_ERRS,
             summary="Change what the auto-run may spend in all")
def auto_run_ceiling(body: SeriesAutoRunCeiling, request: Request, series_id: int = _id()):
    return series_auto_service.set_ceiling(request.state.principal, series_id, body.ceiling_usd)


@router.post("/{series_id}/auto-run/continue", dependencies=[require_permission("jobs.start")],
             response_model=SeriesAutoRunState, responses=_ERRS,
             summary="Go on after the first-episode review, a stop or a raised ceiling")
def auto_run_continue(request: Request, series_id: int = _id()):
    return series_auto_service.resume(request.state.principal, series_id)
