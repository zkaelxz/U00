"""
api/routers/workflow_routes.py -- the drama's pipeline progress for the
React stage bar, and the title page's Overview facts. Thin: see services/workflow_service.py.
Read-only; no network.
"""

from fastapi import APIRouter, Path

from api.auth import require_permission
from api.schemas import TitleOverview, WorkflowProgress, error_responses
from services import workflow_service

router = APIRouter(prefix="/api/workflow", tags=["workflow"])


@router.get("/dramas/{drama_id}/progress", dependencies=[require_permission("library.read")],
            response_model=WorkflowProgress,
            summary="Stage index, per-stage state and whole-drama counts",
            responses=error_responses(404))
def get_progress(drama_id: int = Path(ge=1, le=2**31 - 1)):
    return workflow_service.get_drama_progress(drama_id)


@router.get("/dramas/{drama_id}/overview", dependencies=[require_permission("library.read")],
            response_model=TitleOverview,
            summary="Cost so far, what made the lines, length, owner and sharing",
            responses=error_responses(404))
def get_overview(drama_id: int = Path(ge=1, le=2**31 - 1)):
    return workflow_service.get_title_overview(drama_id)
