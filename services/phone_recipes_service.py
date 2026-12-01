"""services/phone_recipes_service.py -- the reader scripts the PC hands phones, and who may change them.

Only the owner writes here by hand; a content pack's rows are used only while the pack switch is on.
The phone checks each script's hash again before it runs one, and falls back to its built-in copy.
"""

from lib.errors import InvalidInputError, NotFoundError
from services import content_pack_service
from sources import phone_recipes


def _check_name(name: str) -> None:
    if name not in phone_recipes.NAMES:
        raise InvalidInputError("That is not a reader script name.")


def list_recipes() -> list:
    return [{k: r[k] for k in ("name", "version", "sha256", "body")}
            for r in phone_recipes.rows(include_pack=content_pack_service.enabled())]


def put_admin(name: str, body: str) -> dict:
    _check_name(name)
    version = phone_recipes.next_version(name)
    if not phone_recipes.put_recipe(name, version, body, phone_recipes.sha256_of(body), "admin"):
        raise InvalidInputError("That script is empty or too big (64 KB at most).")
    return {"name": name, "version": version, "sha256": phone_recipes.sha256_of(body)}


def remove(name: str) -> None:
    _check_name(name)
    if not phone_recipes.remove(name):
        raise NotFoundError("No script by that name is stored.")
