"""services/comic_options_service.py -- the comic cleaning choices the phone's Grab settings show and, for an admin, change.

They are the PC's own settings (lib/settings_schema.py), so a phone only reads and writes the same values the PC's
Settings screen does, through the same validation. A key the schema does not have yet is left out, so an older PC just
offers fewer choices.
"""

import db
from lib import settings_schema
from lib.errors import InvalidInputError
from services import settings_service

COMIC_KEYS = ("scanlate_hisam_erase", "scanlate_ja_reader", "scanlate_detector")


def _offered() -> list:
    return [settings_schema.BY_KEY[k] for k in COMIC_KEYS if k in settings_schema.BY_KEY]


def options() -> list:
    out = []
    for s in _offered():
        choices = settings_service._choices_for(s.key)
        out.append({"key": s.key, "label": s.label, "kind": "choice" if choices else "bool",
                    "value": settings_service.get(s.key), "choices": list(choices) if choices else []})
    return out


def change(values: dict) -> list:
    offered = {s.key for s in _offered()}
    if not values or any(k not in offered for k in values):
        raise InvalidInputError("Those are not comic cleaning choices this Baihe offers.")
    settings_service.set_settings(values)
    return options()


def account_is_admin(user_id) -> bool:
    """A device token's principal never carries admin rights (device_token_service), so the account itself is
    looked up each time: demoting it takes effect on the next request."""
    user = db.auth_get_user(user_id or 0)
    return bool(user and user["is_admin"] and user["is_active"])
