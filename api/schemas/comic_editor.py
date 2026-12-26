"""api/schemas/comic_editor.py -- the comic editor's writes to one text box
(PATCH .../pages/{page_id}/regions/{region_id}), a new box (POST
.../pages/{page_id}/regions; Remove brush strokes: POST .../pages/{page_id}/erase; DELETE of one takes only a query rev) and its
undo (POST .../pages/{page_id}/undo) under /api/scanlate. All answer with
the page detail (api.schemas.scanlate.ScanlatePageDetail)."""

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from api.schemas.common import LetteringEffects

__all__ = ["ComicRegionFields", "ComicRegionEditRequest", "ComicRegionUndoRequest",
           "ComicRegionNew", "ComicRegionCreateRequest", "MAX_REGION_TEXT_CHARS",
           "ComicEraseStroke", "ComicEraseRequest", "ComicPageCheckedRequest", "ComicPageChecked", "ComicReplaceRequest",
           "ComicReplaceApplyRequest", "ComicReplaceChange", "ComicReplacePreview", "ComicReplaceApplied",
           "ComicReplaceUndoRequest", "ComicReplaceUndone",
           "ComicLayoutLine", "ComicLayoutRegion", "ComicLayoutPreview"]

MAX_REGION_TEXT_CHARS = 2000
_PIXELS = 100_000


class ComicRegionFields(BaseModel):
    """The fields the editor may change, all optional: only the ones sent
    count. text_color null puts the automatic colour back. source_text is the
    original the OCR read, fixable here when it misread; "" is allowed, null is not."""
    model_config = ConfigDict(extra="forbid")
    source_text: Optional[str] = Field(None, max_length=MAX_REGION_TEXT_CHARS)
    translated_text: Optional[str] = Field(None, max_length=MAX_REGION_TEXT_CHARS)
    x: Optional[int] = Field(None, ge=0, le=_PIXELS)
    y: Optional[int] = Field(None, ge=0, le=_PIXELS)
    w: Optional[int] = Field(None, ge=1, le=_PIXELS)
    h: Optional[int] = Field(None, ge=1, le=_PIXELS)
    font_size: Optional[int] = Field(None, ge=6, le=200)
    font_category: Optional[str] = Field(None, min_length=1, max_length=20)
    kind: Optional[str] = Field(None, min_length=1, max_length=20)
    text_color: Optional[str] = Field(None, pattern=r"^#[0-9A-Fa-f]{6}$")
    locked: Optional[bool] = None
    # True leaves the box as drawn: neither erased nor lettered.
    skip: Optional[bool] = None
    align: Optional[Literal["left", "center", "right"]] = None
    outline: Optional[Literal["on", "off"]] = None
    line_spacing: Optional[float] = Field(None, ge=0.7, le=1.6)
    tilt: Optional[float] = Field(None, ge=-45, le=45)
    effects: Optional[LetteringEffects] = None


class ComicRegionEditRequest(BaseModel):
    """expected_rev: the page rev the client read (409 if it moved on).
    expected: the box's values the client saw for any fields it wants
    checked as well, usually the ones it changes."""
    model_config = ConfigDict(extra="forbid")
    expected_rev: int = Field(ge=0, le=2**31 - 1)
    expected: Optional[ComicRegionFields] = None
    changes: ComicRegionFields


class ComicRegionUndoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_rev: int = Field(ge=0, le=2**31 - 1)


class ComicPageCheckedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    checked: bool


class ComicPageChecked(BaseModel):
    page_id: int
    checked: bool


class ComicRegionNew(BaseModel):
    """A text box the user drew: x, y, w, h required, the rest optional
    (empty English, size 18, regular style, a bubble, automatic colour)."""
    model_config = ConfigDict(extra="forbid")
    x: int = Field(ge=0, le=_PIXELS)
    y: int = Field(ge=0, le=_PIXELS)
    w: int = Field(ge=1, le=_PIXELS)
    h: int = Field(ge=1, le=_PIXELS)
    translated_text: Optional[str] = Field(None, max_length=MAX_REGION_TEXT_CHARS)
    font_size: Optional[int] = Field(None, ge=6, le=200)
    font_category: Optional[str] = Field(None, min_length=1, max_length=20)
    kind: Optional[str] = Field(None, min_length=1, max_length=20)
    text_color: Optional[str] = Field(None, pattern=r"^#[0-9A-Fa-f]{6}$")


class ComicRegionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_rev: int = Field(ge=0, le=2**31 - 1)
    region: ComicRegionNew


class ComicEraseStroke(BaseModel):
    """One brushed stroke in page pixels: a round brush of radius r along the points."""
    model_config = ConfigDict(extra="forbid")
    r: int = Field(ge=1, le=200)
    p: list[list[int]] = Field(min_length=1, max_length=400)
    # "restore" paints the page's original pixels back; absent or "erase" paints the area out.
    m: Literal["erase", "restore"] | None = None


class ComicEraseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_rev: int = Field(ge=0, le=2**31 - 1)
    strokes: list[ComicEraseStroke] = Field(min_length=1, max_length=50)


class ComicReplaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    find: str = Field(min_length=1, max_length=200)
    replace: str = Field(max_length=MAX_REGION_TEXT_CHARS)
    case_sensitive: bool = False
    whole_word: bool = False


class ComicReplaceApplyRequest(ComicReplaceRequest):
    # The match count the person previewed; the apply is refused when it moved.
    expected_matches: int = Field(ge=0, le=100_000)


class ComicReplaceChange(BaseModel):
    page_id: int
    region_id: int
    before: str
    after: str


class ComicReplacePreview(BaseModel):
    matches: int
    pages: int
    samples: list[ComicReplaceChange]
    too_many: bool


class ComicReplaceApplied(BaseModel):
    changed: list[ComicReplaceChange]
    skipped: int
    render_started: bool


class ComicReplaceUndoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    changes: list[ComicReplaceChange] = Field(min_length=1, max_length=500)


class ComicReplaceUndone(BaseModel):
    restored: int
    skipped: int
    render_started: bool


class ComicLayoutLine(BaseModel):
    """One line of English in page pixels, level; it is turned about its own middle by the region's angle."""
    text: str
    x: float
    y: float
    w: float
    h: float


class ComicLayoutRegion(BaseModel):
    """tiny: the text fits only at a size that is hard to read. angle: degrees clockwise."""
    id: int
    size: int
    tiny: bool
    angle: float
    lines: list[ComicLayoutLine]


class ComicLayoutPreview(BaseModel):
    page_id: int
    width: int
    height: int
    regions: list[ComicLayoutRegion]
