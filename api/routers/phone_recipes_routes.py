"""
api/routers/phone_recipes_routes.py -- reader scripts the PC hands phones in place of their built-in ones.
Prefix /api/sources/phone-recipes. Phones read them (library.read); writing by hand is the owner's
(admin.settings). The server never runs a script; a phone checks each hash before it does.
"""

from typing import List

from fastapi import APIRouter, Path

from api.auth import require_permission
from api.schemas import PhoneRecipe, PhoneRecipePut, PhoneRecipeRequest, error_responses
from services import phone_recipes_service as svc

router = APIRouter(prefix="/api/sources/phone-recipes", tags=["sources"])

_NAME = Path(pattern=r"^[a-z_]{1,40}$")
_ERR = error_responses(404, 422)


@router.get("", dependencies=[require_permission("library.read")], response_model=List[PhoneRecipe],
            summary="The reader scripts phones use instead of their built-in ones")
def list_phone_recipes():
    return svc.list_recipes()


@router.put("/{name}", dependencies=[require_permission("admin.settings")], response_model=PhoneRecipePut,
            summary="Store a reader script by hand", responses=_ERR)
def put_phone_recipe(body: PhoneRecipeRequest, name: str = _NAME):
    return svc.put_admin(name, body.body)


@router.delete("/{name}", dependencies=[require_permission("admin.settings")], status_code=204,
               summary="Remove a stored reader script (phones go back to the built-in one)", responses=_ERR)
def delete_phone_recipe(name: str = _NAME):
    svc.remove(name)
