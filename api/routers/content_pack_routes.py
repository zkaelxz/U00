"""
api/routers/content_pack_routes.py -- the signed content pack (services/content_pack_service.py).

Every route is local_only(): a fetch makes an outbound request for the PC and the switch changes
what data the app reads. Responses carry names, numbers and booleans only.
"""

from fastapi import APIRouter

from api.auth import local_only
from api.schemas import (ContentPackFetchResult, ContentPackSettingsRequest, ContentPackStatus,
                         error_responses)
from services import content_pack_service as svc
from services import pricing_pack_service  # noqa: F401 -- registers the pricing kind and its overlay
from services import web_bundle_service

router = APIRouter(prefix="/api/system/content-pack", tags=["system"])


@router.get("", dependencies=[local_only()], response_model=ContentPackStatus,
            summary="Which content pack is in use (no network)")
def pack_status():
    return _status()


@router.post("/check", dependencies=[local_only()], response_model=ContentPackFetchResult,
             summary="Fetch the newest content pack from the release repository",
             responses=error_responses(404, 409, 503))
def pack_check():
    return ContentPackFetchResult(**svc.fetch_latest())


@router.post("/settings", dependencies=[local_only()], response_model=ContentPackStatus,
             summary="Turn the content pack, or its web screens, on or off (off uses the built-in copy)")
def pack_settings(body: ContentPackSettingsRequest):
    if body.enabled is not None:
        svc.set_enabled(body.enabled)
    if body.web_bundle is not None:
        web_bundle_service.set_switch(body.web_bundle)
    return _status()


def _status() -> ContentPackStatus:
    return ContentPackStatus(**svc.status(), web_bundle_enabled=web_bundle_service.switch_on(),
                             web_bundle_active=web_bundle_service.active() is not None)
