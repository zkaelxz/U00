"""api/schemas/content_pack.py -- the signed content pack's status and master switch."""

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

__all__ = ["ContentPackStatus", "ContentPackFetchResult", "ContentPackSettingsRequest"]


class ContentPackStatus(BaseModel):
    enabled: bool = Field(description="The master switch; off means every built-in copy is used.")
    pack_version: Optional[int] = Field(None, description="Version of the pack in use; null when none is.")
    kinds: list[str] = Field(description="Kinds of data the pack in use supplies.")
    last_error: Optional[str] = Field(None, description="Why the last fetch failed (fixed text).")
    web_bundle_enabled: bool = Field(False, description="The switch that lets a pack's web screens replace the shipped ones.")
    web_bundle_active: bool = Field(False, description="The web screens are being served from the pack right now.")


class ContentPackFetchResult(BaseModel):
    pack_version: int
    changed: bool = Field(description="False when the server already held this pack or a newer one.")


class ContentPackSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: Optional[StrictBool] = None
    web_bundle: Optional[StrictBool] = None

    @model_validator(mode="after")
    def _needs_a_field(self):
        if self.enabled is None and self.web_bundle is None:
            raise ValueError("Send enabled or web_bundle.")
        return self
