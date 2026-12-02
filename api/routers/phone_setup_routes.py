"""
api/routers/phone_setup_routes.py -- export and import of the owner's phone sites and sites allowed from away, as one file.
Prefix /api/sources/phone-setup. Both routes are PC-only: the file carries the away allow-list, which is
otherwise changed only at the PC, so no device or away session may import it.
"""

from fastapi import APIRouter

from api.auth import local_only
from api.schemas import PhoneSetupFile, PhoneSetupImport, PhoneSetupResult, error_responses
from services import phone_setup_service as svc

router = APIRouter(prefix="/api/sources/phone-setup", tags=["sources"])


@router.get("/export", dependencies=[local_only()], response_model=PhoneSetupFile,
            summary="The phone sites and sites allowed from away as one file")
def export_setup():
    return svc.export_setup()


@router.post("/import", dependencies=[local_only()], response_model=PhoneSetupResult,
             summary="Load a setup file: add to what is saved, or replace it", responses=error_responses(422))
def import_setup(body: PhoneSetupImport):
    f = body.file
    return svc.import_setup([s.model_dump() for s in f.phone_sites], f.allowed_hosts, body.replace,
                            [e.model_dump() for e in f.extension_sites])
