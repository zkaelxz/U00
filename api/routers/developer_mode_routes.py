"""
api/routers/developer_mode_routes.py -- the Developer Mode, Quick read keep and Live keep switches. Thin: see
services/developer_mode_service.py. All routes are `local_only()`: they are PC-side state.
"""

from fastapi import APIRouter

from api.auth import local_only
from api.schemas import DeveloperModeSettings, DeveloperModeSettingsUpdate, LiveKeepCleared, LiveKeepUsage, error_responses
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


@router.get("/live-keep", dependencies=[local_only()], response_model=LiveKeepUsage,
            summary="PC only: how many Live sessions are kept for debugging, and their size")
def live_keep_usage():
    return svc.live_keep_usage()


@router.delete("/live-keep", dependencies=[local_only()], response_model=LiveKeepCleared,
               summary="PC only: delete every Live session kept for debugging")
def clear_live_keep():
    return svc.clear_live_keep()
