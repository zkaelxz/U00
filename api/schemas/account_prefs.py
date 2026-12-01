"""api/schemas/account_prefs.py -- the preferences an account keeps on the server, and a member's own limits."""

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class ReaderLookPrefs(BaseModel):
    """The comic reader's look. `background` is "app" when the reader follows the app's theme (the wire has no null)."""
    model_config = ConfigDict(extra="forbid")
    tap_zones: Optional[Literal["thirds", "sides", "off"]] = None
    background: Optional[Literal["app", "white", "grey", "black"]] = None
    page_number: Optional[bool] = None
    keep_awake: Optional[bool] = None
    brightness: Optional[int] = Field(default=None, ge=40, le=100)
    colour: Optional[Literal["none", "grayscale", "invert"]] = None
    invert_taps: Optional[bool] = None
    crop_borders: Optional[bool] = None
    trim_ads: Optional[bool] = None


class AccountPreferences(BaseModel):
    """Each field is absent until the person has chosen one on some device."""
    model_config = ConfigDict(extra="forbid")
    theme: Optional[Literal["system", "light", "dark", "sepia", "oled"]] = None
    live_focus: Optional[bool] = None
    reader_look: Optional[ReaderLookPrefs] = None



class MemberLimits(BaseModel):
    """A member's own limits and how much of each is used; a limit is None when none is set."""
    daily_job_limit: Optional[int] = None
    jobs_today: int
    monthly_paid_cap_usd: Optional[float] = None
    month_paid_spend_usd: float
    title_limit: int
    titles_owned: int


__all__ = ["AccountPreferences", "MemberLimits", "ReaderLookPrefs"]
