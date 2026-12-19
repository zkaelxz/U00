"""api/schemas/usage.py -- models for the feature-use counter routes (api/routers/usage_routes.py)."""

from typing import List, Optional

from pydantic import BaseModel

__all__ = ["UsagePageRequest", "UsageRow", "UsageOverview"]


class UsagePageRequest(BaseModel):
    page: str = ""


class UsageRow(BaseModel):
    name: str
    last30: int
    total: int


class UsageOverview(BaseModel):
    since: Optional[str] = None
    known_pages: List[str]
    pages: List[UsageRow]
    jobs_manual: List[UsageRow]
    jobs_automatic: List[UsageRow]
    ai: List[UsageRow]
    settings: List[UsageRow]
