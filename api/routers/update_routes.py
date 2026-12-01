"""
api/routers/update_routes.py -- app updates from the public GitHub Releases
(services/update_service.py).

Every route is local_only(): checking makes an outbound request for the PC,
and downloading or starting Setup changes the PC. Under /api/system/, which
the household reverse proxy already refuses. Responses carry names, numbers
and booleans only (no URL, no path).
"""

from fastapi import APIRouter

from api.auth import local_only
from api.schemas import (AppUpdateApplyResponse, UpdateInstallRequest, UpdateInstallResponse,
                         UpdateSettingsRequest, UpdateStatus)
from services import app_update_service, content_pack_service, update_service
from lib.errors import InvalidInputError

router = APIRouter(prefix="/api/system/update", tags=["system"])


@router.get("", dependencies=[local_only()], response_model=UpdateStatus,
            summary="Installed version and the last update check (no network)")
def update_status():
    return UpdateStatus(**update_service.status())


@router.post("/check", dependencies=[local_only()], response_model=UpdateStatus,
             summary="Ask GitHub for the latest release (never downloads)")
def update_check():
    status = UpdateStatus(**update_service.check())
    content_pack_service.refresh_quietly()
    return status


@router.post("/settings", dependencies=[local_only()], response_model=UpdateStatus,
             summary="Turn the once-a-day check, pre-release updates or automatic service updates on or off")
def update_settings(body: UpdateSettingsRequest):
    if body.auto_check is not None:
        update_service.set_auto_check(body.auto_check)
    if body.include_prereleases is not None:
        update_service.set_include_prereleases(body.include_prereleases)
    if body.service_auto_apply is not None:
        app_update_service.set_service_auto_apply(body.service_auto_apply)
    return UpdateStatus(**update_service.status())


@router.post("/download", dependencies=[local_only()], response_model=UpdateStatus,
             status_code=202, summary="Download and verify the newer installer")
def update_download():
    return UpdateStatus(**update_service.start_download())


@router.post("/install", dependencies=[local_only()], response_model=UpdateInstallResponse,
             summary="Open the verified installer's Setup (Windows)")
def update_install(body: UpdateInstallRequest):
    if not body.confirm:
        raise InvalidInputError("Confirm to open Setup.")
    return UpdateInstallResponse(**update_service.install())


@router.post("/app/download", dependencies=[local_only()], response_model=UpdateStatus,
             status_code=202, summary="Download and verify the newer app-only update")
def update_app_download():
    return UpdateStatus(**app_update_service.start_download())


@router.post("/app/apply", dependencies=[local_only()], response_model=AppUpdateApplyResponse,
             status_code=202, summary="Switch to the verified app-only update and restart (Windows)")
def update_app_apply(body: UpdateInstallRequest):
    if not body.confirm:
        raise InvalidInputError("Confirm to update the app and restart it.")
    return AppUpdateApplyResponse(**app_update_service.apply())
