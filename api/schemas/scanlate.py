"""
api/schemas/scanlate.py -- request/response models for the automatic
Scanlate routes (api/routers/scanlate_routes.py). No path, filename or key
field exists on any model.
"""

from typing import Annotated, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from api.schemas.common import LetteringEffects

__all__ = [
    "ScanlateEngine", "ScanlateUploadLimits", "ScanlateConfig", "ScanlateNote",
    "ScanlateRegion", "ScanlatePageDetail", "ScanlatePageNotes", "ScanlateRunNotes",
    "ScanlateUploadResult", "ScanlateRunRequest", "ScanlateRegionRedoRequest",
    "ScanlateRenderRequest", "ScanlateExportRequest", "ScanlateJobStarted",
]


class ScanlateEngine(BaseModel):
    name: str
    label: str
    free: bool
    key_configured: bool


class ScanlateUploadLimits(BaseModel):
    image_types: List[str]
    pdf: bool
    max_image_mb: int
    max_image_megapixels: int
    max_pdf_mb: int
    max_pdf_pages: int
    max_files: int
    max_total_mb: int
    strip_slice_ratio: int
    slice_strips_default: bool


class ScanlateConfig(BaseModel):
    drama_id: int
    source_language: str
    engines: List[ScanlateEngine]
    default_engine: str
    detect_backends: List[str]
    ml_weights_cached: bool
    lama_weights_cached: bool
    ocr_backend: str
    ocr_backend_installed: bool
    art_captions_available: bool
    page_count: int
    pages_with_regions: int
    pages_rendered: int
    job_id: str
    job_running: bool
    upload_limits: ScanlateUploadLimits


class ScanlateNote(BaseModel):
    level: str
    message: str


class ScanlateRegion(BaseModel):
    id: int
    idx: int
    x: int
    y: int
    w: int
    h: int
    source_text: str
    translated_text: str
    font_size: int
    font_category: str
    kind: str
    skip: bool
    include_sfx: bool
    language: Optional[str] = None
    orientation: Optional[str] = None
    # "#rrggbb" set in the editor; None lets the render choose.
    text_color: Optional[str] = None
    # True: Redo and automatic runs keep this box as it is.
    locked: bool = False
    # Per-box lettering looks set in the editor; None keeps the page's own style.
    align: Optional[str] = None
    outline: Optional[str] = None
    line_spacing: Optional[float] = None
    # Degrees set by hand; None keeps the angle read from the original lettering.
    tilt: Optional[float] = None
    # Shadow, gradient and stretch set by hand; None is plain lettering.
    effects: Optional[LetteringEffects] = None


class ScanlatePageDetail(BaseModel):
    id: int
    drama_id: int
    ordinal: int
    width: int
    height: int
    rev: int
    # Editor edits that can be undone one after another (0 after a job or
    # another writer changed the page since the latest one).
    undo_depth: int = 0
    has_rendered: bool
    # False when a Remove brush write was saved but the title's running job kept a render from starting.
    render_started: Optional[bool] = None
    regions: List[ScanlateRegion]
    run_notes: List[ScanlateNote]


class ScanlatePageNotes(BaseModel):
    page_id: int
    ordinal: int
    notes: List[ScanlateNote]


class ScanlateRunNotes(BaseModel):
    drama_id: int
    pages: List[ScanlatePageNotes]


class ScanlateUploadResult(BaseModel):
    added: int
    page_ids: List[int]
    pdf_pages_skipped: int
    strips_sliced: int


class ScanlateRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["missing", "page", "pages", "all"] = "missing"
    page_id: Optional[int] = Field(None, ge=1, le=2**31 - 1)
    confirm: bool = False
    chapter_id: Optional[str] = Field(None, min_length=1, max_length=200)
    engine: Optional[str] = Field(None, min_length=1, max_length=40)
    detect_backend: Literal["auto", "cv", "ml"] = "auto"
    # Also translate the large text drawn on the art (paints it out first).
    art_captions: bool = False
    # The page a reader is on: translate the few untranslated pages after it.
    read_ahead_from: Optional[int] = Field(None, ge=1, le=2**31 - 1)
    # Mode "pages": the pages to redo.
    page_ids: Optional[List[Annotated[int, Field(ge=1, le=2**31 - 1)]]] = Field(
        None, max_length=5000)
    # A redo that translates and typesets the text already read, without detecting or reading again.
    keep_text: bool = False


class ScanlateRegionRedoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_rev: int = Field(ge=0, le=2**31 - 1)
    mode: Literal["both", "translate"] = "both"
    engine: Optional[str] = Field(None, min_length=1, max_length=40)


class ScanlateRenderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_id: Optional[int] = Field(None, ge=1, le=2**31 - 1)
    page_ids: Optional[List[Annotated[int, Field(ge=1, le=2**31 - 1)]]] = Field(
        None, max_length=5000)


class ScanlateExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    formats: List[Literal["zip", "pdf", "cbz"]] = Field(default_factory=lambda: ["zip", "pdf"],
                                                        min_length=1, max_length=3)
    # False writes every page as the original image, whatever has been typeset.
    typeset: bool = True


class ScanlateJobStarted(BaseModel):
    job_id: str
    engine: Optional[str] = None
    mode: Optional[str] = None
