"""api/schemas/content_pack.py -- the signed content pack's status and master switch."""

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, StrictBool

__all__ = ["ContentPackStatus", "ContentPackFetchResult", "ContentPackSettingsRequest"]


class ContentPackStatus(BaseModel):
    enabled: bool = Field(description="The master switch; off means every built-in copy is used.")
    pack_version: Optional[int] = Field(None, description="Version of the pack in use; null when none is.")
    using_previous: bool = Field(description="The newest pack failed its checks, so the one before it is in use.")
    kinds: list[str] = Field(description="Kinds of data the pack in use supplies.")
    last_error: Optional[str] = Field(None, description="Why the last fetch failed (fixed text).")


class ContentPackFetchResult(BaseModel):
    pack_version: int
    changed: bool = Field(description="False when the server already held this pack or a newer one.")


class ContentPackSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
