"""
services/developer_mode_service.py -- the Developer Mode switch and the Quick read keep switch. UI-free.

Developer Mode is stored under `assistant.developer_mode`, the key it had when
the maintenance assistant owned it, so an existing library keeps its setting.
"""

import db
import stored_settings
from engine_backends import echo
from lib.errors import InvalidInputError

_DEVELOPER_MODE_KEY = "assistant.developer_mode"


def developer_mode_enabled() -> bool:
    """Off by default; an unreadable library reads as off."""
    return stored_settings.read("developer_mode") is True


def get_settings() -> dict:
    return {"developer_mode": developer_mode_enabled(),
            "quick_read_keep_pages": stored_settings.read("quick_read_keep_pages") is True}


def set_settings(updates: dict) -> dict:
    """Validates everything before writing anything."""
    cleaned = {}
    for key, value in updates.items():
        if key not in ("developer_mode", "quick_read_keep_pages"):
            raise InvalidInputError("Unknown setting.")
        if not isinstance(value, bool):
            raise InvalidInputError(f"{key} must be true or false.")
        cleaned[key] = value
    if "developer_mode" in cleaned:
        db.set_app_setting(_DEVELOPER_MODE_KEY, cleaned["developer_mode"])
    if "quick_read_keep_pages" in cleaned:
        # Stored without the assistant prefix: its schema row predates the prefix.
        db.set_app_setting("quick_read_keep_pages", cleaned["quick_read_keep_pages"])
    echo.set_enabled(developer_mode_enabled())
    return get_settings()
