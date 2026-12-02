"""
api/routers/phone_sites_routes.py -- the owner's saved list of sites only a phone can open.
Prefix /api/sources/phone-sites. Reading is what Browse on a phone needs (library.read);
changing the list is the owner's (admin.settings). The server never fetches these addresses.
"""

from typing import List

from fastapi import APIRouter, Path

from api.auth import require_permission
from api.schemas import PhoneSite, PhoneSiteRequest, error_responses
from services import phone_sites_service as svc

router = APIRouter(prefix="/api/sources/phone-sites", tags=["sources"])

_ID = Path(ge=1, le=2**31 - 1)
_ERR = error_responses(404, 422)


@router.get("", dependencies=[require_permission("library.read")], response_model=List[PhoneSite],
            summary="The sites only a phone can open, saved once on the PC")
def list_phone_sites():
    return svc.list_sites()


@router.post("", dependencies=[require_permission("admin.settings")], response_model=PhoneSite,
             summary="Save a phone site", responses=_ERR)
def post_phone_site(body: PhoneSiteRequest):
    return svc.add_site(body.name, body.popular_url, body.latest_url, body.lang)


@router.put("/{site_id}", dependencies=[require_permission("admin.settings")], response_model=PhoneSite,
            summary="Change a saved phone site", responses=_ERR)
def put_phone_site(body: PhoneSiteRequest, site_id: int = _ID):
    return svc.update_site(site_id, body.name, body.popular_url, body.latest_url, body.lang)


@router.delete("/{site_id}", dependencies=[require_permission("admin.settings")], status_code=204,
               summary="Remove a saved phone site", responses=_ERR)
def delete_phone_site(site_id: int = _ID):
    svc.remove_site(site_id)
