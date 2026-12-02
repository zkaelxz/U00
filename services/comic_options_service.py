"""services/comic_options_service.py -- the comic cleaning choices the phone's Grab settings show and, for an admin, change.

They are the PC's own settings (lib/settings_schema.py), so a phone only reads and writes the same values the PC's
Settings screen does, through the same validation. A key the schema does not have yet is left out, so an older PC just
offers fewer choices.
"""

import db
from lib import settings_schema
from lib.errors import InvalidInputError
from services import auth_service, settings_service

COMIC_KEYS = ("scanlate_hisam_erase", "scanlate_ja_reader", "scanlate_detector")


def _offered() -> list:
    """Only plain choices and switches kept in the database: never free text (a path), a secret or a developer setting,
    whatever a later settings row under one of these names turns out to be."""
    found = [settings_schema.BY_KEY[k] for k in COMIC_KEYS if k in settings_schema.BY_KEY]
    return [s for s in found if s.type in ("bool", "choice") and s.store == "db" and not s.secret and not s.dev_only]


def downloaded() -> dict:
    """Which optional models are on the PC, so a phone can say a choice falls back instead of looking broken."""
    try:
        from scanlate import scanlate_koharu, scanlate_text_mask
        return {"hisam": bool(scanlate_text_mask.weights_cached()), "koharu": bool(scanlate_koharu.weights_cached())}
    except Exception:
        return {"hisam": False, "koharu": False}


def options() -> list:
    out = []
    for s in _offered():
        choices = settings_service._choices_for(s.key)
        out.append({"key": s.key, "label": s.label, "kind": "choice" if choices else "bool",
                    "value": settings_service.get(s.key), "choices": list(choices) if choices else []})
    return out


def change(values: dict, user_id=None, device_id=None) -> list:
    offered = {s.key for s in _offered()}
    if not values or any(k not in offered for k in values):
        raise InvalidInputError("Those are not comic cleaning choices this Baihe offers.")
    settings_service.set_settings(values)
    # Key names only, never values: the owner can tell which device changed what after a lost phone.
    auth_service.write_audit(user_id, "comic_options.change", f"device {device_id} keys {sorted(values)}")
    return options()


def account_is_admin(user_id) -> bool:
    """A device token's principal never carries admin rights (device_token_service), so the account itself is
    looked up each time: demoting it takes effect on the next request."""
    user = db.auth_get_user(user_id or 0)
    return bool(user and user["is_admin"] and user["is_active"])
