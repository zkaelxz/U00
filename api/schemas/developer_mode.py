"""
api/schemas/developer_mode.py -- request/response models for the Developer Mode route
(api/routers/developer_mode_routes.py).
"""

from typing import Optional

from pydantic import BaseModel, ConfigDict, StrictBool

__all__ = ["DeveloperModeSettings", "DeveloperModeSettingsUpdate", "LiveKeepUsage", "LiveKeepCleared"]


class DeveloperModeSettings(BaseModel):
    developer_mode: bool
    quick_read_keep_pages: bool = False
    live_keep_captions: bool = False


class DeveloperModeSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    developer_mode: Optional[StrictBool] = None
    quick_read_keep_pages: Optional[StrictBool] = None
    live_keep_captions: Optional[StrictBool] = None


class LiveKeepUsage(BaseModel):
    sessions: int
    bytes: int


class LiveKeepCleared(BaseModel):
    deleted: int
