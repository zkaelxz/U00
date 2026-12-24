"""
api/schemas/sources_import.py -- response models for the import
state route (GET /api/sources/{name}/import-state). Text is scrubbed by
the service; no URL field exists on any model.
"""

from typing import List, Literal

from pydantic import BaseModel, Field

from api.schemas.sources import SourceFailedChapter

__all__ = ["SourcesImportRetryRow", "SourcesImportState"]


class SourcesImportRetryRow(SourceFailedChapter):
    status: Literal["failed", "not_attempted", "partial", "needs_ai"]
    keeps_failing: bool = Field(description="The site failed to give it so often that it is retried only on its own.")


class SourcesImportState(BaseModel):
    """Chapters of one series already imported into one drama, and the
    ones the last imports left failed or not attempted. `retry` also lists
    "partial" chapters (interrupted mid-write: check before re-importing)
    and "needs_ai" ones (layout changed: waiting for an AI-recovery confirm);
    `retry_count` counts only the ones to retry together, so not those that keep failing."""
    source: str
    series_id: str
    drama_id: int
    imported_chapter_ids: List[str]
    retry: List[SourcesImportRetryRow]
    retry_count: int
