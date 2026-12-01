"""Preferences a signed-in account keeps on the server so they follow the person to any device."""

import db
from lib.errors import InvalidInputError

KEY = "account_prefs.{}"
# One allowed value list per preference. A new preference is added here and nowhere else, so a
# client can never store a key or value the app doesn't understand.
CHOICES = {"theme": ("system", "light", "dark", "sepia", "oled"), "live_focus": (True, False)}

# The comic reader's look is one object so a device adopts it whole; each field is checked here too, because
# what is stored is read back on every sign-in and must never carry a value the reader can't draw.
LOOK_CHOICES = {"tap_zones": ("thirds", "sides", "off"), "background": ("app", "white", "grey", "black"),
                "colour": ("none", "grayscale", "invert")}
LOOK_FLAGS = ("page_number", "keep_awake", "invert_taps", "crop_borders", "trim_ads")
BRIGHTNESS = (40, 100)


def _clean_look(value) -> dict | None:
    """The reader look with only allowed fields and values, or None when `value` is not an object of them."""
    if not isinstance(value, dict) or not value:
        return None
    out = {}
    for key, v in value.items():
        if key in LOOK_CHOICES and v in LOOK_CHOICES[key]:
            out[key] = v
        elif key in LOOK_FLAGS and isinstance(v, bool):
            out[key] = v
        elif key == "brightness" and isinstance(v, int) and not isinstance(v, bool) and BRIGHTNESS[0] <= v <= BRIGHTNESS[1]:
            out[key] = v
        else:
            return None
    return out


def get(user_id: int) -> dict:
    """The account's saved preferences; a stored value that is no longer allowed is left out."""
    stored = db.get_app_setting(KEY.format(user_id))
    if not isinstance(stored, dict):
        return {}
    out = {k: v for k, v in stored.items() if k in CHOICES and v in CHOICES[k]}
    look = _clean_look(stored.get("reader_look"))
    if look:
        out["reader_look"] = look
    return out


def update(user_id: int, changes: dict) -> dict:
    """Saves the preferences in `changes` (each must be allowed) and returns the whole set.
    Done in one read-modify-write so two devices saving at once don't undo each other's key."""
    for key, value in changes.items():
        if key == "reader_look":
            if _clean_look(value) != value:
                raise InvalidInputError("'reader_look' can't be set to that.")
        elif key not in CHOICES or value not in CHOICES[key]:
            raise InvalidInputError(f"'{key}' can't be set to that.")

    def merge(row):
        merged = dict(row) if isinstance(row, dict) else {}
        merged.update(changes)
        return merged
    db.update_app_setting(KEY.format(user_id), merge, default={})
    return get(user_id)
