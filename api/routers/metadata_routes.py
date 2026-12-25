"""
api/routers/metadata_routes.py -- Media analysis and metadata auto-fill.
See services/metadata_service.py: autofill returns a
suggestion only; apply writes whitelisted fields. Autofill fetches a page
and calls an LLM, so it takes a slot from the shared LLM cap. Romanize credits
writes only the *_romanized fields; it is lines.edit plus
engines.paid for a paid engine, and takes a slot from the shared LLM cap
(api/llm_slots.py; 429 when busy).
"""

from fastapi import APIRouter, Path, Request
from api.auth import require_engines_allowed, require_permission
from api.llm_slots import llm_slot
from api.routers.library_routes import to_detail
from api.schemas import (AutofillApply, AutofillRequest, AutofillSuggestion, DramaDetail,
                         KnownPlatforms, MediaAnalysis, RomanizeCreditsRequest,
                         RomanizeCreditsResult, error_responses)
from services import metadata_service

router = APIRouter(prefix="/api/metadata", tags=["metadata"])

_ERRS = error_responses(404, 422, 503)


@router.get("/platforms", dependencies=[require_permission("library.read")], response_model=KnownPlatforms,
            summary="Known official platforms, for the Details auto-fill (static list)", responses=_ERRS)
def get_platforms():
    return metadata_service.list_platforms()


@router.post("/dramas/{drama_id}/analyze-media", dependencies=[require_permission("library.read")], response_model=MediaAnalysis,
             summary="ffprobe the drama's stored media (numbers/booleans only)",
             responses=_ERRS)
def analyze_media(drama_id: int = Path(ge=1)):
    return metadata_service.analyze_media(drama_id)


@router.post("/dramas/{drama_id}/autofill", dependencies=[require_permission("media.import_url")], response_model=AutofillSuggestion,
             summary="Suggest metadata from a public page or pasted text (writes nothing)",
             responses=error_responses(404, 422, 503, 429))
def autofill(payload: AutofillRequest, request: Request, drama_id: int = Path(ge=1)):
    require_engines_allowed(request, payload.engine)
    with llm_slot(request):
        return metadata_service.autofill_suggestion(
            drama_id, url=payload.url, page_text=payload.page_text, engine_name=payload.engine)


@router.post("/dramas/{drama_id}/romanize-credits", dependencies=[require_permission("lines.edit")],
             response_model=RomanizeCreditsResult,
             summary="Romanize the credits with an LLM and store them beside the originals",
             responses=error_responses(400, 404, 422, 503, 403, 429))
def romanize_credits(payload: RomanizeCreditsRequest, request: Request, drama_id: int = Path(ge=1)):
    # A drama-metadata write (lines.edit) that also calls an engine: a
    # paid one needs engines.paid, checked against the engine that will run.
    # Resolved once, so the engine checked is the engine that runs.
    engine = metadata_service.romanize_engine_name(drama_id, payload.engine)
    require_engines_allowed(request, engine)
    with llm_slot(request):
        return metadata_service.romanize_credits(drama_id, engine)


@router.post("/dramas/{drama_id}/autofill/apply", dependencies=[require_permission("lines.edit")],
             response_model=DramaDetail,
             summary="Write chosen autofill fields to the drama; returns drama detail",
             responses=_ERRS)
def apply_autofill(payload: AutofillApply, drama_id: int = Path(ge=1)):
    return to_detail(metadata_service.apply_autofill(drama_id, payload.model_dump(exclude_none=True)))
