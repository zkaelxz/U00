"""
api/schemas/comic.py -- request/response models for the comic viewer
routes (api/routers/comic_routes.py). No path or filename field exists on
any model.
"""

from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from api.schemas.common import PlaceTime

__all__ = ["ComicPage", "ComicChapter", "ComicPageList", "ComicRegion", "ComicPageRegions", "ComicPanel", "ComicPagePanels", "ComicViewPrefs",
           "ComicProgress", "ComicViewPrefsView", "ComicProgressRequest", "ComicVisibilityRequest",
           "ComicVisibilityResult", "ComicCoverRequest", "ComicCoverResult", "ComicStartChapterRequest", "ComicStartChapterResult", "ComicResliceRequest", "ComicResliceResult", "ComicSourceChapter",
           "ComicSourceChapters", "ComicChapterMarksRequest", "ComicChapterMark", "ComicChapterMarks"]


class ComicPage(BaseModel):
    id: int
    ordinal: int
    width: int
    height: int
    has_rendered: bool
    has_regions: bool
    # Text left as drawn (a title, credits, a big sound effect) that a tap in the reader can translate.
    has_left_text: bool = False
    image_version: int
    chapter_id: Optional[str] = None
    chapter_page: int = 0
    hidden: bool = False
    cover: bool = False
    cover_guess: bool = False
    # The proofreader marked this page done in the comic editor.
    checked: bool = False


class ComicChapter(BaseModel):
    id: str
    title: str
    known: bool
    first_page: int
    page_count: int
    hidden_count: int
    # The chapter's page on its source (display-safe), "" when not known.
    url: str = ""
    read: bool = False
    bookmarked: bool = False


class ComicPageList(BaseModel):
    drama_id: int
    media_type: str
    reading_mode_default: Literal["paged", "vertical"]
    page_count: int
    pages: List[ComicPage]
    hidden_count: int = 0
    source_language: str = ""
    chapters: List[ComicChapter] = Field(default_factory=list)


class ComicRegion(BaseModel):
    idx: int
    x: int
    y: int
    w: int
    h: int
    translated_text: str
    source_text: str
    kind: str


class ComicPageRegions(BaseModel):
    page_id: int
    width: int
    height: int
    regions: List[ComicRegion]
    left_as_drawn: List[ComicRegion] = Field(default_factory=list)


class ComicPanel(BaseModel):
    """A panel as fractions (0..1) of the page's width and height."""
    x: float
    y: float
    w: float
    h: float


class ComicPagePanels(BaseModel):
    page_id: int
    panels: List[ComicPanel]


class ComicViewPrefs(BaseModel):
    """How the reader shows a title: the same choices the viewer keeps per title."""
    model_config = ConfigDict(extra="forbid")
    mode: Literal["vertical", "paged", "webtoon"]
    rtl: StrictBool
    fit: Literal["width", "height", "original"]
    typeset: StrictBool
    text: StrictBool
    # Defaults keep prefs saved before the double-page option valid.
    spread: Literal["auto", "single", "double"] = "auto"
    coverAlone: StrictBool = True


class ComicProgress(BaseModel):
    last_page: int
    percent_complete: float


class ComicViewPrefsView(BaseModel):
    view_prefs: ComicViewPrefs | None = None


class ComicProgressRequest(PlaceTime):
    model_config = ConfigDict(extra="forbid")
    page: int = Field(ge=1, le=1_000_000)


class ComicVisibilityRequest(BaseModel):
    """Hide or restore pages: by page ids, or the first/last `count` pages of
    one chapter. Exactly one of the two."""
    model_config = ConfigDict(extra="forbid")
    hidden: bool
    page_ids: Optional[List[int]] = Field(None, min_length=1, max_length=2000)
    chapter_id: Optional[str] = Field(None, min_length=1, max_length=200)
    edge: Optional[Literal["first", "last", "all"]] = None
    count: int = Field(1, ge=1, le=100)


class ComicVisibilityResult(BaseModel):
    changed: int
    hidden_count: int


class ComicCoverRequest(BaseModel):
    """Mark or unmark pages as covers: shown as drawn and left alone by automatic runs."""
    model_config = ConfigDict(extra="forbid")
    cover: bool
    page_ids: List[int] = Field(min_length=1, max_length=2000)


class ComicCoverResult(BaseModel):
    changed: int
    cover_count: int


class ComicStartChapterRequest(BaseModel):
    """Start a new chapter at this page; a blank title is numbered by the reader."""
    model_config = ConfigDict(extra="forbid")
    page_id: int = Field(ge=1)
    title: str = Field("", max_length=200)


class ComicStartChapterResult(BaseModel):
    changed: int


class ComicResliceRequest(BaseModel):
    """Re-cut the pages a site sliced through a drawing; without `confirm` only says what would change."""
    model_config = ConfigDict(extra="forbid")
    chapter_id: Optional[str] = Field(None, max_length=200)
    confirm: StrictBool = False


class ComicResliceResult(BaseModel):
    runs: int
    pages_before: int
    pages_after: int
    pages_with_text: int
    regions_kept: int
    regions_trimmed: int
    forced_cuts: int
    applied: bool


class ComicChapterMarksRequest(BaseModel):
    """Mark chapters read or unread, or bookmark them; a field left out is not changed."""
    model_config = ConfigDict(extra="forbid")
    chapter_ids: List[str] = Field(min_length=1, max_length=5000)
    read: Optional[bool] = None
    bookmarked: Optional[bool] = None


class ComicChapterMark(BaseModel):
    id: str
    read: bool
    bookmarked: bool


class ComicChapterMarks(BaseModel):
    chapters: List[ComicChapterMark]


class ComicSourceChapter(BaseModel):
    chapter_id: str = ""
    title: str
    # Display-safe link on the source site; "" for a chapter imported by id.
    url: str = ""
    imported: bool


class ComicSourceChapters(BaseModel):
    mode: Literal["adapter", "links", "none"]
    source: str = ""
    series_id: str = ""
    # Adapter sites: the chapter ids already imported (the list itself comes from the series job).
    imported_ids: List[str] = Field(default_factory=list)
    chapters: List[ComicSourceChapter] = Field(default_factory=list)
