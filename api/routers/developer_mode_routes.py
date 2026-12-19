"""
api/routers/developer_mode_routes.py -- the Developer Mode and Quick read keep switches. Thin: see
services/developer_mode_service.py. Both routes are `local_only()`: they are PC-side state.
"""

from fastapi import APIRouter

from api.auth import local_only
from api.schemas import DeveloperModeSettings, DeveloperModeSettingsUpdate, error_responses
from services import developer_mode_service as svc

router = APIRouter(prefix="/api/developer-mode", tags=["developer-mode"])


@router.get("", dependencies=[local_only()], response_model=DeveloperModeSettings,
            summary="PC only: whether Developer Mode and keeping Quick read pages are on")
def get_settings():
    return svc.get_settings()


@router.post("", dependencies=[local_only()], response_model=DeveloperModeSettings,
             summary="PC only: turn Developer Mode / keeping Quick read pages on or off",
             responses=error_responses(422))
def post_settings(body: DeveloperModeSettingsUpdate):
    return svc.set_settings(body.model_dump(exclude_unset=True))
