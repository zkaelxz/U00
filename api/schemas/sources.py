"""api/schemas/sources.py -- Sources, Discover and tracked-series shapes.
"""

from typing import Annotated, Any, Dict, List, Literal, Optional, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from api.schemas.common import ConfirmRequest, JobStarted

__all__ = [
    "ComicOptionsUpdate",
    "PhoneSyncRequest",
    "PhoneSyncResponse",
    "PhoneSyncRow",
    "PhoneSyncStored",
    "PhoneRecipe",
    "PhoneRecipeRequest",
    "PhoneRecipePut",
    "PhoneSetupFile",
    "PrivateSite",
    "PhoneSetupImport",
    "PhoneSetupResult",
    "PhoneSetupSite",
    "PhoneSite",
    "PhoneSiteRequest",
    "KnownTitle",
    "KnownTitleList",
    "KnownTitleCreate",
    "KnownTitleDelete",
    "KnownTitleDeleted",
    "KnownTitleSeedResult",
    "DiscoverPlatforms",
    "DiscoverSearchLinks",
    "SourceSupports",
    "SourceSummary",
    "SourceStageHealth",
    "SourceHealth",
    "SourceTierResult",
    "SourceDetail",
    "SourceAttempt",
    "SourceCacheStats",
    "SourcesSettings",
    "SourceProfileVersion",
    "SourceProfileDomain",
    "SourceFailedChapter",
    "TrackedSeries",
    "SourceTrackedMoveRequest",
    "SourceMoveChapter",
    "SourceMovePreview",
    "SourceMovePair",
    "SourceMoveDone",
    "SourceSavedMoveRequest",
    "SourceMigration",
    "SourceMigrateSearchRequest",
    "SourceChapterMatchRequest",
    "SourceChapterMatch",
    "SourceNotification",
    "SourceToggle",
    "SourcePaceRequest",
    "SourceExtensionOnlyRequest",
    "SourceExtensionOnly",
    "SourcesSettingsUpdate",
    "SourceCacheClearRequest",
    "SourceProfileRollbackRequest",
    "SourceTrackRequest",
    "DiscoverTranslateQueryRequest",
    "DiscoverTranslateQueryResult",
    "ExtensionSite",
    "DiscoverBaihehubSearchRequest",
    "DiscoverBaihehubHit",
    "DiscoverBaihehubResult",
    "DiscoverImportSuggestionRequest",
    "DiscoverImportSuggestion",
    "DiscoverBulkExtractRequest",
    "DiscoverNavigationHelpRequest",
    "DiscoverJobStarted",
    "DiscoverJobResult",
    "DiscoverBulkEntry",
    "DiscoverBulkCommitRequest",
    "DiscoverBulkCommitResult",
    "SourcesSearchRequest",
    "SourcesSeriesRequest",
    "SourcesBrowseRequest",
    "SourcesJobStarted",
    "SourcesChapterPages",
    "SourcesJobResult",
    "SourcesChapterImportRequest",
    "SourcesChapterSaveRequest",
    "SourcesUrlPreviewRequest",
    "SourceSigninOpenRequest",
    "SourceSigninForgetRequest",
    "SourceSigninForgetResult",
    "SourceTierTestRequest",
    "SourceTrackedDramaRequest",
    "SourceTrackedSaveRequest",
    "SourceTrackedAutoImportRequest",
    "SourcesProxyRequest",
    "SourceDomainList",
    "SourceDomainsUpdate",
    "SourceDomainProposal",
    "SourceDomainProposalAction",
    "SourceDomainProposalDismissed",
    "LncrawlStatus",
    "LncrawlImportRequest",
]


# --- Discover catalog -------------------------------------------------------
class KnownTitle(BaseModel):
    id: int
    title_original: Optional[str] = None
    title_en: Optional[str] = None
    author: Optional[str] = None
    tags: Optional[str] = None
    summary_en: Optional[str] = None
    summary_original: Optional[str] = None
    source_name: Optional[str] = None
    source_url: Optional[str] = None
    language: Optional[str] = None
    media_type: Optional[str] = None
    created_at: Optional[str] = None


class KnownTitleList(BaseModel):
    titles: List[KnownTitle]
    total: int


class KnownTitleCreate(BaseModel):
    """Whitelisted manual-add fields; unknown fields are 422."""
    model_config = ConfigDict(extra="forbid")
    title_original: str = Field(max_length=300)
    title_en: str = Field("", max_length=300)
    author: str = Field("", max_length=300)
    tags: str = Field("", max_length=500)
    summary_en: str = Field("", max_length=5000)
    summary_original: str = Field("", max_length=5000)
    source_name: str = Field("", max_length=100)
    source_url: str = Field("", max_length=2000)
    language: str = Field(max_length=10)
    media_type: str = Field(max_length=40)


class KnownTitleDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: bool = False


class KnownTitleDeleted(BaseModel):
    deleted: bool
    id: int


class KnownTitleSeedResult(BaseModel):
    added: int
    total: int


class DiscoverPlatforms(BaseModel):
    platforms: List[Dict[str, Any]]


class DiscoverSearchLinks(BaseModel):
    links: List[Dict[str, Any]]


# ---------------------------------------------------------------------------
# Sources registry and status. Read-only; the write
# request models below follow.
# the write request models below. No proxy URL, path or query string is ever
# part of these shapes.
# ---------------------------------------------------------------------------
class SourceSupports(BaseModel):
    search: bool
    popular: bool = False
    latest: bool = False
    get_series: bool
    get_chapters: bool
    get_pages: bool
    download_page: bool
    get_chapter_text: bool
    get_audio_url: bool
    login: bool


class SourceSummary(BaseModel):
    name: str
    display_name: str
    homepage: str = Field(default="", description="The site's front page (https), empty when the source has no site.")
    content_types: List[str]
    languages: List[str]
    supports: SourceSupports
    import_supported: bool
    auth_supported: bool
    supports_adult_toggle: bool
    needs_browser: bool = False
    enabled: bool
    adult_enabled: bool
    watermark_auto: bool = Field(description="Saved chapters get the site watermark removed where one is proven.")
    health: str = Field(description="green, yellow or red.")
    has_saved_signin: bool
    pace: str = Field(description="careful, normal or fast.")
    fast_allowed: bool = Field(description="False until the adapter records evidence for fast.")
    slowed_down: bool = Field(description="True while this session's automatic slowdown is active.")
    extension_only: bool = Field(default=False, description="The person marked this source as working only through the browser extension.")
    filter_schema: Dict[str, List[str]] = Field(default_factory=dict, description="Available filter keys and their selectable values for popular/latest, empty when the source supports no filters.")


class SourceStageHealth(BaseModel):
    """How one stage of a fetch last went, from real use. `last_error_category` is the last failure's,
    also after a success since."""
    stage: Literal["search", "series", "chapters", "pages"]
    light: Optional[Literal["green", "yellow", "red"]] = Field(
        default=None, description="green when the last try worked, yellow after a failure, red once it "
                                  "keeps failing; null while the stage has not been used.")
    last_success: Optional[float] = None
    last_failure: Optional[float] = None
    last_error_category: Optional[str] = Field(default=None, description="As in SourceHealth.")


class SourceHealth(BaseModel):
    light: str
    consecutive_failures: int
    last_success: Optional[float] = None
    last_failure: Optional[float] = None
    last_error_type: Optional[str] = None
    last_error_category: Optional[str] = Field(
        default=None, description="blocked, site_down, page_missing, layout_changed, slow, "
                                  "needs_sign_in or other; null when there is no error.")
    last_latency: Optional[float] = None
    unavailable_until: Optional[float] = None
    retry_after: Optional[float] = None
    stages: List[SourceStageHealth] = Field(description="The stages this source has, in the order a fetch takes them.")


class SourceTierResult(BaseModel):
    tested: bool
    ok: bool
    reason: Optional[str] = None
    detail: Optional[str] = None
    at: Optional[float] = None


class SourceDetail(SourceSummary):
    status: str
    technical_status: str
    access_method: Optional[str] = None
    content_access_status: str
    authentication_required: str
    purchase_required: str
    technical_protection: str
    automation_permission: str
    ai_ml_use: str
    tiers: Dict[str, SourceTierResult]
    technical: Dict[str, Any]
    terms: Dict[str, Any] = Field(description="Recorded findings, information only. "
                                  "Enforcement is off: never read this as permitted.")
    terms_enforced: bool
    health_detail: SourceHealth
    extension_marked_at: Optional[float] = None
    extension_note: str = ""
    extension_works_without: bool = Field(
        default=False, description="A Static or Browser test passed after the marker was set.")


class SourceAttempt(BaseModel):
    url: str = Field(description="scheme+host+path only.")
    created_at: Optional[float] = None
    tier: Optional[str] = None
    test_now: bool = False
    ok: Optional[bool] = None
    technical_status: Optional[str] = None
    capability_status: Optional[str] = None
    reasons: List[str] = []
    lines: List[str] = []
    handoff: Optional[Dict[str, Any]] = None


class SourceCacheStats(BaseModel):
    entries: int
    bytes: int


class ExtensionSite(BaseModel):
    name: str
    host: str
    # Present for sites on the owner's private list; the built-in names carry only name and host.
    lang: str = ""
    content_type: str = ""
    screenshot_only: bool = False
    extension_only: bool = True
    rotating: bool = Field(False, description="The address carries a number that changes, so the PC owner can edit it.")


class PrivateSite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr = Field(min_length=1, max_length=60)
    url: StrictStr = Field(min_length=1, max_length=500)
    lang: StrictStr = Field(min_length=2, max_length=2)
    content_type: StrictStr = Field(min_length=3, max_length=20)
    screenshot_only: StrictBool = False
    extension_only: StrictBool = True


class SourcesSettings(BaseModel):
    pace_min_delay: float
    pace_max_delay: float
    max_concurrent: int
    max_retries: int
    session_break_min_requests: int
    session_break_max_requests: int
    session_break_min_delay: float
    session_break_max_delay: float
    cache_mode: str
    cache_max_mb: int = Field(0, description="Kept-cache size ceiling in MB; 0 = no limit.")
    check_interval_hours: int
    auto_queue_new_chapters: bool
    demo_source_enabled: bool
    extraction_diagnostics: bool
    import_allowed_hosts: List[str] = Field(default_factory=list, description="Sites without a reader that links may be imported from away from the PC.")
    blacktoon_host: str = Field("", description="The address of the rotating extension-only site as the owner last set it; empty means the built-in one.")
    proxy_configured: bool = Field(description="Whether a proxy is set. The URL is never returned.")
    cache_modes: List[str]
    cache: SourceCacheStats
    extension_sites: List[ExtensionSite] = Field(default_factory=list, description="Sites that work only through the browser extension, shown read-only.")


class SourceProfileVersion(BaseModel):
    version: Optional[int] = None
    kind: Optional[str] = None
    status: Optional[str] = None
    origin: Optional[str] = None
    created_at: Optional[float] = None
    approved: bool = False
    failures: int = 0
    last_failure_reason: Optional[str] = None
    last_used: Optional[float] = None


class SourceProfileDomain(BaseModel):
    domain: str
    versions: List[SourceProfileVersion]


class SourceFailedChapter(BaseModel):
    """A chapter an import or a save could not get."""
    chapter_id: str
    title: str
    error: str
    attempts: int = Field(description="How many times in a row the site failed to give this chapter.")
    last_attempt: Optional[float] = Field(description="When it last did; null when it never has.")
    error_category: Optional[str] = Field(description="As in SourceHealth; null when the last failure was not the site's.")


class TrackedSeries(BaseModel):
    source: str
    series_id: str
    title: str
    url: str
    drama_id: Optional[int] = None
    last_checked: Optional[float] = None
    next_check_at: Optional[float] = Field(default=None, description="When a scheduled check next looks at this series; null while none will.")
    last_check_error: Optional[str] = None
    extension_only: bool = Field(default=False, description="Scheduled checks skip this series: its source works only through the browser extension.")
    # New chapters are also saved as CBZ files (comic sources).
    save_cbz: bool = False
    failing_saves: List[SourceFailedChapter] = Field(default_factory=list, description="Chapters those saves keep failing to get, so they are tried less and less often. Shown to the account that saves the series.")
    auto_import: Optional[bool] = Field(default=None, description="Import new chapters into the linked title; null follows the global Auto-import switch.")
    site_trouble: Optional[Literal["removed", "silent", "unreadable"]] = Field(default=None, description="Why the series may need another source. removed: its source is gone; silent: the site doesn't answer; unreadable: the site answers, but the last check could not read this series.")
    silent_since: Optional[float] = Field(default=None, description="When a silent site last answered; null when it never has.")


class SourceNotification(BaseModel):
    id: int
    source: str
    series_id: str
    chapter_id: str
    title: Optional[str] = None
    created_at: float
    dismissed: bool


# Sources config writes.
class SourceToggle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class SourcePaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pace: str = Field(max_length=20, description="careful, normal or fast (fast only where allowed).")


class SourceExtensionOnlyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    extension_only: StrictBool
    note: Optional[StrictStr] = Field(default=None, max_length=200)


class SourceExtensionOnly(BaseModel):
    extension_only: bool
    extension_marked_at: Optional[float] = None
    extension_note: str = ""
    extension_works_without: bool = False


class SourcesSettingsUpdate(BaseModel):
    """Partial update. `extra=forbid`: http_proxy_url, page_server_enabled and
    any unknown key are rejected (422). Ranges are checked by the service;
    pace_min_delay also has a floor at the built-in default (service check)."""
    model_config = ConfigDict(extra="forbid")
    pace_min_delay: Optional[float] = None
    pace_max_delay: Optional[float] = None
    max_concurrent: Optional[int] = None
    max_retries: Optional[int] = None
    session_break_min_requests: Optional[int] = None
    session_break_max_requests: Optional[int] = None
    session_break_min_delay: Optional[float] = None
    session_break_max_delay: Optional[float] = None
    cache_mode: Optional[str] = Field(None, max_length=40)
    cache_max_mb: Optional[int] = None
    check_interval_hours: Optional[int] = None
    auto_queue_new_chapters: Optional[StrictBool] = None
    demo_source_enabled: Optional[StrictBool] = None
    extraction_diagnostics: Optional[StrictBool] = None
    import_allowed_hosts: Optional[List[Annotated[str, Field(max_length=300)]]] = Field(None, max_length=100)
    blacktoon_host: Optional[str] = Field(None, max_length=300)


class SourceCacheClearRequest(ConfirmRequest):
    pass


class SourceProfileRollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)


class SourceTrackRequest(BaseModel):
    """Track (`tracked=true`) or untrack one series. Fetches nothing."""
    model_config = ConfigDict(extra="forbid")
    source: str = Field(min_length=1, max_length=60)
    series_id: str = Field(min_length=1, max_length=200)
    tracked: StrictBool = True
    title: str = Field("", max_length=300)
    url: str = Field("", max_length=1000)
    drama_id: Optional[int] = Field(None, ge=1)


# ---------------------------------------------------------------------------
# Discover network helpers -- /api/discover/...
# ---------------------------------------------------------------------------
class DiscoverTranslateQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: str = Field(max_length=500)
    engine: Optional[str] = Field(None, max_length=40,
                                  description="None = Claude, the Discover default (checked as paid).")


class DiscoverTranslateQueryResult(BaseModel):
    query: str
    translated: str
    engine: str


class DiscoverBaihehubSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: str = Field(max_length=500)


class DiscoverBaihehubHit(BaseModel):
    title: str
    url: str
    snippet: str


class DiscoverBaihehubResult(BaseModel):
    results: List[DiscoverBaihehubHit]
    fallback_url: str


class DiscoverImportSuggestionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(max_length=2000)
    engine: Optional[str] = Field(None, max_length=40)


class DiscoverImportSuggestion(BaseModel):
    """A suggestion only; nothing is written. Apply it with POST /api/discover/titles."""
    suggestion: Dict[str, str]
    found: bool
    needs_manual: bool
    message: str


class DiscoverBulkExtractRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    urls: List[str] = Field(min_length=1, max_length=10)
    source_label: str = Field("", max_length=100)
    engine: Optional[str] = Field(None, max_length=40)


class DiscoverNavigationHelpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(max_length=2000)
    goal: str = Field(max_length=500)
    target_language: str = Field("English", max_length=20)
    engine: Optional[str] = Field(None, max_length=40)


class DiscoverJobStarted(JobStarted):
    pass


class DiscoverJobResult(BaseModel):
    """`result` is the job's own result once set: bulk extract
    {entries, pages, source_label}; navigation help {labels, steps,
    needs_manual, message}. Nothing run yet in this process: status "idle",
    job_id "", progress 0, no result."""
    job_id: str
    status: Optional[str] = None
    progress: float
    message: str
    result: Optional[Dict[str, Any]] = None


class DiscoverBulkEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(max_length=300)
    author: str = Field("", max_length=300)
    tags: str = Field("", max_length=500)
    source_url: str = Field("", max_length=2000)
    has_audio_drama: StrictBool = False
    language: str = Field("zh", max_length=10)
    # From the bulk-extract result: the server stores its own full URL for
    # it and ignores source_url (which the result shows without a query).
    entry_id: Optional[str] = Field(None, max_length=40)


class DiscoverBulkCommitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entries: List[DiscoverBulkEntry] = Field(min_length=1, max_length=500)
    source_label: str = Field("", max_length=100)


class DiscoverBulkCommitResult(BaseModel):
    added: int
    skipped: int
    ids: List[int]


# ---------------------------------------------------------------------------
# Sources search / series -- /api/sources/...
# ---------------------------------------------------------------------------
class SourcesSearchRequest(BaseModel):
    """Names and text only, never URLs (adapters build their own)."""
    model_config = ConfigDict(extra="forbid")
    query: str = Field(max_length=200)
    sources: Optional[List[str]] = Field(None, max_length=100)


class SourcesSeriesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    series_id: str = Field(max_length=200)


class SourcesBrowseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["popular", "latest"]
    page: int = Field(default=1, ge=1, le=50)
    filters: Optional[Dict[str, str]] = None


class SourcesChapterPages(BaseModel):
    page_count: int


class SourcesJobStarted(BaseModel):
    job_id: str


class SourcesJobResult(BaseModel):
    """`result` (only once done): search {kind, query, cancelled, results,
    errors, per_source_counts}, series {kind, source, series_id, info,
    chapters} or migrate {kind, query, cancelled, asked, candidates, errors}
    with candidates {source, series_id, title, url, cover_url, phone_cover,
    tier (strong, possible, weak), verified, needs_open, error, already_tracked,
    reasons, flags}, best first. URLs are scheme+host+path only; text is scrubbed. Series
    and migrate jobs also carry the `source` and `series_id` they were started for, also
    while queued/running, so a page can tell whether the run is its own. A job that has not
    run in this process answers status "idle" (job_id "", progress 0)."""
    job_id: str
    status: Optional[str] = None
    progress: Optional[float] = None
    message: Optional[str] = None
    result: Optional[Dict[str, Any]] = None
    source: Optional[str] = None
    series_id: Optional[str] = None


# ---------------------------------------------------------------------------
# Sources chapter import (services/sources_import_service.py). Results
# are read with GET /api/sources/jobs/{job_id}/result (SourcesJobResult).
# ---------------------------------------------------------------------------
class SourcesChapterImportRequest(BaseModel):
    """Chapter ids only: never chapter objects or URLs (the job re-fetches
    the series' chapter list and keeps these ids). The drama must exist."""
    model_config = ConfigDict(extra="forbid")
    series_id: str = Field(min_length=1, max_length=200)
    chapter_ids: List[StrictStr] = Field(min_length=1, max_length=200)
    drama_id: int = Field(ge=1)


class SourcesChapterSaveRequest(BaseModel):
    """Chapter ids of one comic series to save as CBZ files on this PC
    (services/sources_save_service.py). Ids only, like an import."""
    model_config = ConfigDict(extra="forbid")
    series_id: str = Field(min_length=1, max_length=200)
    chapter_ids: List[StrictStr] = Field(min_length=1, max_length=200)
    # None follows the source's setting (on unless the person turned it off for the site).
    remove_watermark: Optional[StrictBool] = None


# ---------------------------------------------------------------------------
# Sources paste-a-URL preview and novel import
# (services/sources_url_service.py, services/sources_import_service.py).
# Results are read with GET /api/sources/jobs/{job_id}/result.
# ---------------------------------------------------------------------------
class SourcesUrlPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: StrictStr = Field(min_length=1, max_length=2000)


# ---------------------------------------------------------------------------
# Sources sign-in, tier tests, check-now, tracked-series drama
# link and the proxy (services/sources_signin_service.py,
# services/sources_tracking_service.py, services/sources_registry_service.py).
# Jobs are read with GET /api/sources/jobs/{job_id}/result.
# ---------------------------------------------------------------------------
class SourceSigninOpenRequest(BaseModel):
    """`url`: a page on the source's own site ("" = its login page)."""
    model_config = ConfigDict(extra="forbid")
    url: StrictStr = Field("", max_length=2000)


class SourceSigninForgetRequest(ConfirmRequest):
    pass


class SourceSigninForgetResult(BaseModel):
    source: str
    forgotten: bool
    has_saved_signin: bool


class SourceTierTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tier: Literal["static", "browser", "signed_in"]
    url: StrictStr = Field(min_length=1, max_length=2000)


class SourceTrackedDramaRequest(BaseModel):
    """Which drama a tracked series auto-imports into (null = none)."""
    model_config = ConfigDict(extra="forbid")
    source: str = Field(min_length=1, max_length=60)
    series_id: str = Field(min_length=1, max_length=200)
    drama_id: Optional[int] = Field(None, ge=1)


class SourceTrackedMoveRequest(BaseModel):
    """Move a tracked series to the open series on another source."""
    model_config = ConfigDict(extra="forbid")
    source: str = Field(min_length=1, max_length=60)
    series_id: str = Field(min_length=1, max_length=200)
    new_source: str = Field(min_length=1, max_length=60)
    new_series_id: str = Field(min_length=1, max_length=200)
    mark_new_seen: StrictBool = Field(False, description="Chapters only the new source lists count as already seen instead of being announced. The preview ignores it.")


class SourceSavedMoveRequest(BaseModel):
    """Make the open series on a source save into an existing saved folder."""
    model_config = ConfigDict(extra="forbid")
    source_dir: str = Field(min_length=1, max_length=255, description="`source` of a saved series (GET /api/saved-comics/series).")
    series_dir: str = Field(min_length=1, max_length=255, description="`series` of that saved series.")
    new_source: str = Field(min_length=1, max_length=60)
    new_series_id: str = Field(min_length=1, max_length=200)


class SourceMoveChapter(BaseModel):
    title: str
    saved: Optional[bool] = Field(None, description="Already saved in the title (absent for chapters only the new source lists).")


class SourceMovePreview(BaseModel):
    source: str
    series_id: str
    drama_id: Optional[int] = None
    matched: List[SourceMoveChapter] = Field(description="On both sources: kept as they are.")
    only_old: List[SourceMoveChapter] = Field(description="Only on the old source: stay saved, nothing new will come for them.")
    new: List[SourceMoveChapter] = Field(description="Only on the new source: what the next check announces unless they are marked as seen.")
    match_ratio: float = Field(description="Share of the old chapters that matched, 0 to 1.")
    ambiguous: int = Field(description="Chapters left unmatched because their number is listed more than once.")
    mark_new_seen_default: bool = Field(description="Suggested `mark_new_seen`: true for a poor match or a long list of new chapters.")
    save_folder: Literal["adopt", "separate", "none"] = Field(description="adopt: new chapters are saved beside the old files; separate: the new source has a folder of its own; none: nothing is saved.")
    warnings: List[str]


class SourceMovePair(BaseModel):
    old_chapter_id: str
    new_chapter_id: str


class SourceMoveDone(BaseModel):
    tracked: List[TrackedSeries]
    migration_id: int
    pairs: List[SourceMovePair] = Field(description="Matched chapters, for moving a reading place; empty for a saved folder, whose files keep their names.")


class SourceMigration(BaseModel):
    id: int
    kind: Literal["tracked", "saved"]
    title: str
    old_source: str = Field(description="A source name; for a saved series, the name of its source folder.")
    old_series_id: str = Field(description="A series id; for a saved series, the name of its folder.")
    new_source: str
    new_series_id: str
    moved_at: float
    can_undo: bool


class SourceMigrateSearchRequest(BaseModel):
    """Find a tracked or saved series on the other sources. Names and ids only, never URLs."""
    model_config = ConfigDict(extra="forbid")
    kind: Literal["tracked", "saved"]
    source: str = Field(min_length=1, max_length=255, description="A source name; for a saved series, its `source` (GET /api/saved-comics/series).")
    series_id: str = Field(min_length=1, max_length=255, description="A series id; for a saved series, its `series`.")
    query: Optional[str] = Field(None, max_length=200, description="Another name to look for. Left out: the names stored for the series.")
    sources: Optional[List[str]] = Field(None, min_length=1, max_length=100, description="Ask only these sources. Left out: every enabled one but the series' own.")


_ChapterTitles = Annotated[List[Annotated[str, Field(max_length=300)]], Field(max_length=5000)]


class SourceChapterMatchRequest(BaseModel):
    """Two lists of chapter titles, each in listing order."""
    model_config = ConfigDict(extra="forbid")
    old: _ChapterTitles
    new: _ChapterTitles


class SourceChapterMatch(BaseModel):
    """Positions in the two lists sent."""
    pairs: List[Tuple[int, int]] = Field(description="(old, new) positions of the same chapter.")
    old_only: List[int]
    new_only: List[int]


class SourceTrackedAutoImportRequest(BaseModel):
    """Whether one tracked series imports its new chapters automatically (null = follow the global switch)."""
    model_config = ConfigDict(extra="forbid")
    source: str = Field(min_length=1, max_length=60)
    series_id: str = Field(min_length=1, max_length=200)
    auto_import: Optional[StrictBool]


class SourceTrackedSaveRequest(BaseModel):
    """Whether a tracked comic series' new chapters are saved as CBZ files."""
    model_config = ConfigDict(extra="forbid")
    source: str = Field(min_length=1, max_length=60)
    series_id: str = Field(min_length=1, max_length=200)
    save_cbz: StrictBool


class SourcesProxyRequest(BaseModel):
    """"" clears it. Never returned: settings carry `proxy_configured` only."""
    model_config = ConfigDict(extra="forbid")
    url: StrictStr = Field("", max_length=500)


# Domain lists of sources that move between domains (PC-only routes). host or
# host:port only: never a scheme, path or query.
class SourceDomainList(BaseModel):
    source: str
    display_name: str
    domains: List[str] = Field(description="host or host:port (443 implicit), tried in this order (https).")
    default_domains: List[str] = Field(description="The adapter's own list.")
    customized: bool = Field(description="True when the owner's saved list is in use.")
    last_good: Optional[str] = Field(
        default=None, description="The host that last answered (tried first); null if none.")
    pending_proposals: int


class SourceDomainsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    domains: List[StrictStr] = Field(min_length=1, max_length=10,
                                     description="host or host:port, e.g. example.com, in order.")


class SourceDomainProposal(BaseModel):
    source: str
    display_name: str
    host: str
    found_at: float


class SourceDomainProposalAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: StrictStr = Field(min_length=1, max_length=60)
    host: StrictStr = Field(min_length=1, max_length=260)


class SourceDomainProposalDismissed(BaseModel):
    dismissed: bool


# --- Import with lightnovel-crawler (external program) ----------------------
class LncrawlStatus(BaseModel):
    """Booleans only: never the program's path."""
    installed: bool
    path_configured: bool


class LncrawlImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: StrictStr = Field(..., min_length=1, max_length=2000)
    chapters: Literal["all", "first", "last"] = "all"
    count: Optional[StrictInt] = Field(None, ge=1, le=5000)
    mode: Literal["append", "replace"] = "replace"


class PhoneSiteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr = Field(min_length=1, max_length=60)
    popular_url: StrictStr = Field("", max_length=500)
    latest_url: StrictStr = Field("", max_length=500)
    lang: StrictStr = Field(min_length=2, max_length=2)


class PhoneSite(BaseModel):
    id: int
    name: str
    # The address the phone matches pages against: the Popular list, or the Latest one when that is all there is.
    url: str
    popular_url: str
    latest_url: str
    lang: str


class ComicOptionsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    values: Dict[StrictStr, Union[StrictBool, StrictStr]]


class PhoneSetupSite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr = Field(min_length=1, max_length=60)
    popular_url: StrictStr = Field("", max_length=500)
    latest_url: StrictStr = Field("", max_length=500)
    lang: StrictStr = Field(min_length=2, max_length=2)


class PhoneSetupFile(BaseModel):
    """The one file that carries the owner's phone sites and the sites allowed from away between installs."""
    model_config = ConfigDict(extra="forbid")
    version: StrictInt = Field(1, ge=1, le=1)
    phone_sites: List[PhoneSetupSite] = Field(default_factory=list, max_length=30)
    allowed_hosts: List[StrictStr] = Field(default_factory=list, max_length=100)
    # The owner's private list of sites with no reader (labels for the Sources table and Grab list).
    extension_sites: List[PrivateSite] = Field(default_factory=list, max_length=50)


class PhoneSetupImport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file: PhoneSetupFile
    replace: StrictBool = False


class PhoneSetupResult(BaseModel):
    sites_added: int
    sites_skipped: int
    hosts_added: int
    extension_sites_added: int = 0


class PhoneSyncRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: StrictStr = Field(min_length=1, max_length=2000)
    kind: Literal["tracked", "reads"]
    payload: StrictStr = Field(max_length=100000)
    updated_ms: StrictInt = Field(ge=0, le=2**53)
    deleted: StrictBool = False


class PhoneSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    since: StrictInt = Field(0, ge=0)
    rows: List[PhoneSyncRow] = Field(default_factory=list, max_length=500)


class PhoneSyncStored(PhoneSyncRow):
    seq: int


class PhoneSyncResponse(BaseModel):
    rows: List[PhoneSyncStored]
    seq: int
    # True when the phone's cursor was ahead of the PC's (data was lost there): the phone sends everything again.
    reset: bool


class PhoneRecipeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: StrictStr = Field(min_length=1, max_length=70000)


class PhoneRecipePut(BaseModel):
    name: str
    version: int
    sha256: str


class PhoneRecipe(PhoneRecipePut):
    body: str
