"""api/schemas/series.py -- /api/series: the Series page (titles and
counts), rename, delete and copying glossary terms between series. Ids,
names and counts only; no owner ids, paths or term translations."""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

__all__ = ["SeriesTidyItem", "SeriesTidyLeftOut", "SeriesTidyPreview", "SeriesTidyRequest", "SeriesTidyResult", "SeriesTidyDone", "SeriesAutoRunState", "SeriesAutoRunOn", "SeriesAutoRunCeiling", "SeriesListItem", "SeriesListResponse", "SeriesTitle", "SeriesPage",
           "SeriesRenameRequest", "SeriesRenameResult", "SeriesDeletePreview",
           "SeriesDeleteRequest", "SeriesDeleteResult", "SeriesCopyTermsRequest",
           "SeriesCopyTermsPreview", "SeriesCopyTermsResult", "SeriesDefaultsField",
           "SeriesDefaults", "TitleSettingSource", "TitleSettingSources", "SeriesDefaultsUpdate", "SeriesDefaultsTitle",
           "SeriesDefaultsPreview", "SeriesDefaultsApplyRequest", "SeriesDefaultsApplyResult",
           "SeriesTmxImportRequest", "SeriesTmxImportResult", "SeriesSpeakerModeRequest",
           "SeriesSpeakerModeResult", "SeriesStreamerRequest", "SeriesStreamerResult", "SeriesHiddenRequest", "SeriesHiddenResult", "ConsistencyTitleLines", "ConsistencyExample",
           "ConsistencyRendering", "ConsistencyTerm", "ConsistencySummary", "SeriesConsistencyReport"]

_ID: dict[str, Any] = dict(ge=1, le=2**31 - 1)


class SeriesListItem(BaseModel):
    id: int
    name: str
    is_private: bool
    owned_by_me: bool = Field(description="The signed-in viewer created it.")
    title_count: int
    glossary_term_count: int
    streamer: Optional[str] = Field(None, description="The streamer the Library files it under; null: none.")
    hidden_from_library: bool = False
    cover_title_id: Optional[int] = Field(
        None, description="A visible title of the series that has cover art; its /api/dramas/{id}/cover is the folder picture.")


class SeriesListResponse(BaseModel):
    items: List[SeriesListItem]


class SeriesTitle(BaseModel):
    id: int
    title_en: Optional[str] = None
    title_zh: Optional[str] = None
    media_type: Optional[str] = None
    status: Optional[str] = None
    episode_number: Optional[int] = None
    release_date: Optional[str] = None
    line_count: int
    translated_count: int = 0


class SeriesPage(BaseModel):
    id: int
    name: str
    is_private: bool
    owned_by_me: bool
    can_edit: bool = Field(description="The viewer may rename it and copy terms into it.")
    has_instructions: bool
    glossary_term_count: int
    character_count: int
    speaker_mode: Literal["auto", "solo"] = Field(
        description="solo: one creator, so speaker detection keeps one speaker.")
    streamer: Optional[str] = None
    hidden_from_library: bool = False
    titles: List[SeriesTitle]


class SeriesRenameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=1000)


class SeriesRenameResult(BaseModel):
    id: int
    name: str


class SeriesDeletePreview(BaseModel):
    series_id: int
    name: str
    title_count: int
    glossary_term_count: int
    character_count: int
    translation_memory_count: int
    dismissal_count: int
    word_replacement_count: int
    style_profile_count: int = Field(description="The learned style profile (0 or 1).")
    has_instructions: bool
    needs_typed_confirm: bool = Field(description="It holds something: confirm_text DELETE.")
    job_running: bool


class SeriesDeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: StrictBool = False
    confirm_text: str = Field("", max_length=20)


class SeriesDeleteResult(BaseModel):
    deleted: bool
    series_id: int
    titles_kept: int
    glossary_terms_deleted: int
    characters_deleted: int


class SeriesCopyTermsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_series_id: StrictInt = Field(**_ID)


class SeriesCopyTermsPreview(BaseModel):
    series_id: int
    source_series_id: int
    new_count: int
    skipped_count: int
    replacements_new: int = Field(0, description="Word replacements the copy would add.")
    new_terms: List[str] = Field(description="The first 50 terms that would be added.")
    skipped_terms: List[str] = Field(description="The first 50 already there.")


class SeriesCopyTermsResult(BaseModel):
    series_id: int
    source_series_id: int
    added: int
    skipped: int
    replacements_added: int = 0


class SeriesDefaultsField(BaseModel):
    key: str
    label: str
    group: str = Field(description="translate or transcribe")
    type: str = Field(description="bool, int, number or choice")
    choices: Optional[List[str]] = None
    min: Optional[float] = None
    max: Optional[float] = None


class SeriesDefaults(BaseModel):
    series_id: int
    # Any: a bool must stay a bool and a whole number a number (no coercion).
    settings: Dict[str, Any]
    fields: List[SeriesDefaultsField]


class TitleSettingSource(BaseModel):
    key: str
    label: str
    group: str = Field(description="translate or transcribe")
    value: Any = Field(None, description="What a run uses")
    source: str = Field(description="title (its own value), series (equal to the series default) "
                                    "or settings_default (the title has none)")
    series_value: Any = Field(None, description="The series default, when it has one")
    differs_from_series: bool


class TitleSettingSources(BaseModel):
    drama_id: int
    series_id: Optional[int] = None
    series_name: Optional[str] = None
    settings: List[TitleSettingSource]


class SeriesDefaultsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    settings: Dict[str, Any] = Field(description="setting: value; {} clears every default. "
                                                 "The service checks keys, types and bounds.")


class SeriesDefaultsTitle(BaseModel):
    id: int
    title_en: Optional[str] = None
    title_zh: Optional[str] = None
    changes: Dict[str, Dict[str, Any]] = Field(description='setting: {"from": ..., "to": ...}')
    unsuited: List[str] = Field(description="Defaults skipped: not for this title's language.")


class SeriesDefaultsPreview(BaseModel):
    series_id: int
    mode: str
    title_count: int
    changed_titles: int
    fields_changed: int
    job_running: bool
    titles: List[SeriesDefaultsTitle]


class SeriesDefaultsApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["fill", "overwrite"] = "fill"


class SeriesDefaultsApplyResult(BaseModel):
    series_id: int
    mode: str
    title_count: int
    titles_changed: int
    fields_changed: int


class SeriesTmxImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tmx: str = Field(min_length=1, max_length=5_000_000, description="The TMX file's text.")


class SeriesTmxImportResult(BaseModel):
    series_id: int
    added: int
    skipped: int = Field(description="Sources the series already had; their stored translation is kept.")


class SeriesSpeakerModeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["auto", "solo"]


class SeriesSpeakerModeResult(BaseModel):
    series_id: int
    speaker_mode: Literal["auto", "solo"]


class SeriesStreamerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    streamer: str = Field(max_length=1000, description="Empty clears it.")


class SeriesHiddenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hidden: StrictBool


class SeriesHiddenResult(BaseModel):
    series_id: int
    hidden: bool


class SeriesStreamerResult(BaseModel):
    series_id: int
    streamer: Optional[str]


class SeriesAutoRunState(BaseModel):
    series_id: int
    on: bool
    ceiling_usd: float = Field(description="What the auto-run may spend on its episodes in all.")
    spent_usd: float
    left_usd: float
    reviewed: bool = Field(description="The first episode was checked and Continue pressed.")
    hold: str = Field(description="Why it is waiting for the owner; empty when it is going.")
    hold_kind: Literal["", "review", "stopped", "ceiling", "queue"]
    current_drama_id: Optional[int] = None
    episodes_run: int
    can_steer: bool = Field(description="The caller may change the ceiling and press Continue: "
                                        "whoever switched auto-run on, or an admin at the PC.")


class SeriesAutoRunOn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ceiling_usd: float = Field(gt=0, le=1000, description="Required: a paid run always starts from a figure the owner saw.")


class SeriesAutoRunCeiling(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ceiling_usd: float = Field(gt=0, le=1000)


class ConsistencyTitleLines(BaseModel):
    drama_id: int
    line_count: int
    line_ids: List[int] = Field(description=(
        "The lines a redo takes: empty unless the rendering is flagged, without the ones marked "
        "Checked; capped."))


class ConsistencyExample(BaseModel):
    drama_id: int
    line_id: int
    idx: int
    en: str


class ConsistencyRendering(BaseModel):
    text: str
    kind: Literal["glossary", "other", "unnamed"] = Field(
        description="glossary: the term's required English. other: a different name. "
                    "unnamed: no name in the line (never flagged).")
    count: int
    flagged: bool
    titles: List[ConsistencyTitleLines]
    examples: List[ConsistencyExample]


class ConsistencyTerm(BaseModel):
    term_id: int
    term_original: str
    term_translation: str
    renderings: List[ConsistencyRendering]
    flagged_lines: int


class ConsistencySummary(BaseModel):
    titles_scanned: int
    lines_scanned: int
    terms_checked: int
    terms_found: int
    names_with_several_renderings: int
    flagged_lines: int
    glossary_missing_lines: int


class SeriesConsistencyReport(BaseModel):
    series_id: int
    truncated: bool
    summary: ConsistencySummary
    terms: List[ConsistencyTerm]


class SeriesTidyItem(BaseModel):
    series_id: int
    name: str
    title_id: int
    title: str
    media_type: Optional[str] = None
    outcome: Literal["remove", "keep"] = Field(description="remove: nothing saved, the series is deleted and the title kept; "
                                                           "keep: its names and characters stay with the title.")
    glossary_terms: int
    characters: int
    pre_ticked: bool


class SeriesTidyLeftOut(BaseModel):
    reason: str
    count: int


class SeriesTidyPreview(BaseModel):
    items: List[SeriesTidyItem]
    left_out: List[SeriesTidyLeftOut]


class SeriesTidyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    series_ids: List[StrictInt] = Field(max_length=2000)


class SeriesTidyDone(BaseModel):
    series_id: int
    name: str
    title: str


class SeriesTidyResult(BaseModel):
    saved_copy: Optional[str] = Field(default=None, description="File name of the library copy saved first.")
    removed: List[SeriesTidyDone]
    kept_with_title: List[SeriesTidyDone]
    skipped: List[int]
