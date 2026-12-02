"""
api/routers/extension_comic_options_routes.py -- the comic cleaning choices on the phone's Grab settings.
Behind the device token like the rest of /api/ext-bridge. Any device reads the choices; changing one is the PC
owner's call (the account must be an admin account; its device is added at the PC and a promotion revokes earlier devices), because it changes cost and graphics use
for everyone.
"""

from fastapi import APIRouter, Request

from api.auth import require_device_token
from api.schemas import ComicOptionsUpdate
from lib.errors import ForbiddenError
from services import comic_options_service as svc

router = APIRouter(prefix="/api/ext-bridge", tags=["extension"])


def _is_admin_device(request: Request) -> bool:
    return svc.account_is_admin((getattr(request.state, "principal", None) or {}).get("user_id"))


@router.get("/comic-options", dependencies=[require_device_token()],
            summary="Device token: the comic cleaning choices and whether this device may change them")
def get_comic_options(request: Request):
    return {"options": svc.options(), "can_change": _is_admin_device(request), "downloaded": svc.downloaded()}


@router.put("/comic-options", dependencies=[require_device_token()],
            summary="Device token, admin account: change comic cleaning choices")
def put_comic_options(body: ComicOptionsUpdate, request: Request):
    if not _is_admin_device(request):
        raise ForbiddenError("Only the owner's account can change these.")
    return {"options": svc.change(body.values, (request.state.principal or {}).get("user_id"),
                                     (request.state.principal or {}).get("device_token_id")), "can_change": True,
            "downloaded": svc.downloaded()}
