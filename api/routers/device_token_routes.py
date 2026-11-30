"""
api/routers/device_token_routes.py -- browser-extension device tokens.
Thin: the rules live in `services/device_token_service.py`.

    GET  /api/auth/device-tokens                     authenticated()   my extension devices
    POST /api/auth/device-tokens                     extension.send    add one (token shown once)
    POST /api/auth/device-tokens/{device_token_id}/revoke
                                                     authenticated()   revoke one of mine
    DELETE /api/auth/device-tokens/{device_token_id} authenticated()   delete one of my revoked ones
    GET  /api/extension/devices                      local_only()      everyone's
    POST /api/extension/devices                      local_only()      add one for an admin account
    POST /api/extension/devices/{device_token_id}/revoke
                                                     local_only()      revoke anyone's
    DELETE /api/extension/devices/{device_token_id}  local_only()      delete anyone's revoked one

The own routes act only on the caller's tokens: the user id comes from the
session, never the request, and an id that isn't one of the caller's live
tokens is a 404 whether or not it exists. Listing and revoking need no
permission, so someone who lost `extension.send` can still see and revoke
what they made. With sign-in off they answer 404 (the owner at the PC has
no account). Everyone's tokens are for the owner at the PC only
(`local_only()`, like the rest of `/api/extension/*`, which Caddy also
refuses): the household listener never serves them. Responses
never carry a hash; the create response is the only one with the token,
and like every response here it is `Cache-Control: no-store`.
"""

from fastapi import APIRouter, Path, Request

from api.auth import (authenticated, client_ip, is_auth_enabled, is_local_request, local_only,
                      require_permission)
from api.no_store import no_store_json
from api.schemas import (AdminDeviceTokenCreateRequest, AdminDeviceTokenList, DeviceTokenCreated, DeviceTokenCreateRequest,
                         DeviceTokenDeleted, DeviceTokenList, DeviceTokenRevoked, error_responses)
from services import device_token_service as svc
from lib.errors import NotFoundError

router = APIRouter(tags=["auth"])

_MAX_ID = 2 ** 62   # past SQLite's integer range the lookup would raise, not 404
_TokenId = Path(..., ge=1, le=_MAX_ID)


def _own(request: Request) -> dict:
    if not is_auth_enabled(request.app):
        raise NotFoundError("Not found.")
    return request.state.principal


@router.get("/api/auth/device-tokens", dependencies=[authenticated()],
            response_model=DeviceTokenList, summary="My browser-extension devices")
def list_own(request: Request):
    principal = _own(request)
    return no_store_json(DeviceTokenList(tokens=svc.list_own(principal["user_id"]),
                                     max_active=svc.MAX_LIVE_TOKENS))


@router.post("/api/auth/device-tokens", dependencies=[require_permission("extension.send")],
             response_model=DeviceTokenCreated,
             summary="Add a browser-extension device (the token is shown once)",
             responses=error_responses(409, 422, 429))
def create(body: DeviceTokenCreateRequest, request: Request):
    principal = _own(request)
    return no_store_json(DeviceTokenCreated(**svc.create_token(
        principal, body.label, body.expires_in_days, ip=client_ip(request),
        at_pc=is_local_request(request))))


@router.post("/api/auth/device-tokens/{device_token_id}/revoke",
             dependencies=[authenticated()], response_model=DeviceTokenRevoked,
             summary="Revoke one of my browser-extension devices")
def revoke_own(request: Request, device_token_id: int = _TokenId):
    principal = _own(request)
    return no_store_json(DeviceTokenRevoked(**svc.revoke_own(
        principal["user_id"], device_token_id, ip=client_ip(request))))


@router.delete("/api/auth/device-tokens/{device_token_id}", dependencies=[authenticated()],
               response_model=DeviceTokenDeleted,
               summary="Delete one of my revoked browser-extension devices from the list")
def delete_own(request: Request, device_token_id: int = _TokenId):
    principal = _own(request)
    return no_store_json(DeviceTokenDeleted(**svc.delete_own(
        principal["user_id"], device_token_id, ip=client_ip(request))))


@router.get("/api/extension/devices", dependencies=[local_only()],
            response_model=AdminDeviceTokenList, summary="PC only: every browser-extension device")
def admin_list():
    return no_store_json(AdminDeviceTokenList(tokens=svc.admin_list()))


@router.post("/api/extension/devices", dependencies=[local_only()], response_model=DeviceTokenCreated,
             summary="PC only: add an extension device for an admin account (token shown once)",
             responses=error_responses(404, 409, 422, 429))
def admin_create(body: AdminDeviceTokenCreateRequest, request: Request):
    return no_store_json(DeviceTokenCreated(**svc.create_token_at_pc(
        body.label, body.expires_in_days, user_id=body.user_id, ip=client_ip(request))))


@router.post("/api/extension/devices/{device_token_id}/revoke", dependencies=[local_only()],
             response_model=DeviceTokenRevoked, summary="PC only: revoke anyone's extension device")
def admin_revoke(request: Request, device_token_id: int = _TokenId):
    return no_store_json(DeviceTokenRevoked(**svc.admin_revoke(
        device_token_id, request.state.principal.get("user_id"),
        at_pc=is_local_request(request))))


@router.delete("/api/extension/devices/{device_token_id}", dependencies=[local_only()],
               response_model=DeviceTokenDeleted,
               summary="PC only: delete anyone's revoked extension device from the list")
def admin_delete(request: Request, device_token_id: int = _TokenId):
    return no_store_json(DeviceTokenDeleted(**svc.admin_delete(
        device_token_id, request.state.principal.get("user_id"))))
