"""
api/routers/phone_sync_routes.py -- a phone's followed titles and read marks, kept per account on the PC.
POST /api/sources/phone-sync takes the phone's newer rows and answers with what changed since its last sync.
Reading and writing are the caller's own rows only (library.read); the account is never taken from the body.
"""

from fastapi import APIRouter, Request

from api.auth import principal_user_id, require_permission
from api.schemas import PhoneSyncRequest, PhoneSyncResponse, error_responses
from services import phone_sync_service as svc

router = APIRouter(prefix="/api/sources/phone-sync", tags=["sources"])


@router.post("", dependencies=[require_permission("library.read")], response_model=PhoneSyncResponse,
             summary="Sync this phone's followed titles and read marks with the PC", responses=error_responses(422))
def post_phone_sync(body: PhoneSyncRequest, request: Request):
    # The local owner (no sign-in) shares account 0, like the notification list.
    return svc.sync(principal_user_id(request) or 0, body.since, [r.model_dump() for r in body.rows], body.now)
