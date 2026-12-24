"""api/schemas/system.py -- System-level shapes: health, diagnostics overview, jobs,
settings and engine keys.
"""

from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from api.schemas.common import ConfirmRequest, TimingPreferences, TimingPreferencesUpdate

__all__ = [
    "MonthSpendStatus",
    "MonthCounterResetResult",
    "HealthResponse",
    "MetaResponse",
    "AppVersionInfo",
    "PcProfileStatus",
    "PcProfileSavedStatus",
    "PcProfilePinRequest",
    "PcProfileSetPinRequest",
    "DependencyStatus",
    "FileCompleteness",
    "GpuStatus",
    "ModelEngineVersion",
    "RunningJob",
    "DiagnosticsOverview",
    "RemoteHealthState",
    "RemoteHealthCheck",
    "RemoteCertificateCheck",
    "RemoteDdnsCheck",
    "RemoteHealth",
    "RemoteSetup",
    "RemoteSetupStep",
    "RemoteSetupFields",
    "RemoteSetupSignInRequest",
    "RemoteIpCheckStatus",
    "RemoteIpCheckSetRequest",
    "RemoteIpCheckClearRequest",
    "RemoteIpCheckTestResult",
    "JobRecord",
    "JobListResponse",
    "JobQueuePosition",
    "JobQueueSummary",
    "SettingsPreferences",
    "SettingsChoices",
    "SettingsOverview",
    "SettingsUpdateRequest",
    "JobCancelResult",
    "QuickReadRun",
    "QuickReadRecent",
    "QuickReadRunList",
    "QuickReadDropResult",
    "JobDeleteResult",
    "JobForceStopResult",
    "JobsClearFinishedResult",
    "ArtifactInfo",
    "EngineKeySetRequest",
    "EngineKeyClearRequest",
    "EngineKeyResult",
    "EndpointUrlSetRequest",
    "EndpointUrlResult",
    "OcrBackendStatus",
]


class HealthResponse(BaseModel):
    status: str = Field(description="`ok` whenever the server can answer at all.")


class PcProfileStatus(BaseModel):
    pin_set: bool = Field(description="A PIN exists, so the PC window opens on Guest.")
    guest: bool = Field(description="The PC window is on Guest now: private titles are hidden.")


class PcProfileSavedStatus(PcProfileStatus):
    hidden: int = Field(0, description="How many titles or series were marked private.")


class PcProfilePinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pin: StrictStr = Field(max_length=64)


class PcProfileSetPinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    new_pin: StrictStr = Field(max_length=64)
    hide_existing: StrictBool = Field(False, description="Also mark every title and series made "
                                      "at the PC private.")
    current_pin: Optional[StrictStr] = Field(None, max_length=64)


class MetaResponse(BaseModel):
    app: str
    api_version: str
    environment: str = Field(description="`development` or `production`; empty on the "
                                         "household listener.")
    local: bool = Field(description="True when this request would pass a PC-only (local_only) "
                                    "route: the viewer is at the PC. A UI hint only; those "
                                    "routes still enforce it.")
    pc_profile: Optional[PcProfileStatus] = Field(
        None, description="The PC window's Owner/Guest state; null unless this request is the "
                          "PC window with sign-in off (the only place profiles apply).")
    features: Dict[str, bool] = Field(default_factory=dict,
                                      description="Feature switches (`jellyfin`, `sources`, "
                                                  "`extension`): false when the area is switched "
                                                  "off, so the UI hides it.")


class AppVersionInfo(BaseModel):
    version: Optional[str] = Field(None, description="This copy's version; null for an installed "
                                                     "copy whose manifest.json can't be read.")
    released: Optional[str] = Field(None, description="An installed copy's release date "
                                                      "(YYYY-MM-DD), from its build stamp.")
    source_copy: bool = Field(description="A source checkout, not a copy installed with Setup.")
    commit_date: Optional[str] = Field(None, description="A source checkout's commit date "
                                                         "(YYYY-MM-DD); null without git.")


class DependencyStatus(BaseModel):
    installed: bool
    powers: str
    tier: str


class FileCompleteness(BaseModel):
    missing_top_level: List[str]
    all_present: bool


class GpuStatus(BaseModel):
    available: bool
    name: Optional[str] = None
    vram_used_gb: Optional[float] = None
    vram_total_gb: Optional[float] = None
    torch_cuda_version: Optional[str] = None
    message: Optional[str] = None


class ModelEngineVersion(BaseModel):
    name: str
    version: Optional[str] = None
    url: Optional[str] = None
    installed: bool
    package: Optional[str] = None
    help: Optional[str] = None


class RunningJob(BaseModel):
    job_id: str
    status: Optional[str] = None
    progress: Optional[float] = None
    message: str = ""
    error: Optional[str] = None
    description: Optional[str] = None
    gpu_touching: bool = False
    started_at: Optional[float] = None
    finished_at: Optional[float] = None


class DiagnosticsOverview(BaseModel):
    """A read-only snapshot of Diagnostics' routine view -- no admin action (install/upgrade/delete) is exposed
    here; those are PC-only routes under /api/diagnostics. Log lines and
    job messages/errors are redacted."""
    dependencies: dict[str, DependencyStatus]
    file_completeness: FileCompleteness
    library_writable: bool
    gpu: GpuStatus
    model_engine_versions: List[ModelEngineVersion]
    running_jobs: List[RunningJob]
    recent_log_lines: List[str]


RemoteHealthState = Literal["off", "unknown", "not_configured", "ok", "warn", "critical"]


class RemoteHealthCheck(BaseModel):
    state: RemoteHealthState
    message: str


class RemoteCertificateCheck(RemoteHealthCheck):
    days_left: Optional[int] = None


class RemoteDdnsCheck(RemoteHealthCheck):
    configured: bool


class RemoteHealth(BaseModel):
    """GET /api/diagnostics/remote-health: the last scheduled check of remote
    access. States, whole days, Unix times and fixed messages only: never the
    public name, an address, a URL or a path."""
    state: Literal["off", "unknown", "ok", "warn", "critical"]
    message: str
    checked_at: Optional[float] = None
    since: Optional[float] = None
    certificate: RemoteCertificateCheck
    ddns: RemoteDdnsCheck
    listener: RemoteHealthCheck


class RemoteSetupStep(BaseModel):
    id: str
    title: str
    state: Literal["done", "todo", "problem", "manual"]
    message: str
    who: Literal["app", "you", "menu"]


class RemoteSetupFields(BaseModel):
    public_url: bool
    google_client_id: bool
    google_client_secret: bool


class RemoteSetup(BaseModel):
    """GET /api/diagnostics/remote-setup (PC only): one state per setup step
    and fixed sentences. Never the public name, the Google id or secret, an
    address or a path."""
    steps: list[RemoteSetupStep]
    next: Optional[str] = None
    # Whether each sign-in setting is in .env or loaded (booleans, never the values).
    fields: RemoteSetupFields
    # .env holds a sign-in setting Baihe hasn't loaded: it reads them at start-up.
    restart_needed: bool = False


class RemoteSetupSignInRequest(BaseModel):
    """Write-only: the secret never comes back and errors never echo it. A
    field left out (or null) keeps what .env already holds."""
    model_config = ConfigDict(extra="forbid")
    public_url: Optional[str] = Field(None, repr=False)
    google_client_id: Optional[str] = Field(None, repr=False)
    google_client_secret: Optional[str] = Field(None, repr=False)
    confirm: StrictBool = False


class RemoteIpCheckStatus(BaseModel):
    """Whether the public-address check is set; never the address."""
    configured: bool


class RemoteIpCheckSetRequest(BaseModel):
    """Write-only: `value` may carry a token, so it is never echoed back and
    validation errors never include it."""
    model_config = ConfigDict(extra="forbid")
    value: str = Field(..., repr=False)
    confirm: StrictBool = False


class RemoteIpCheckClearRequest(ConfirmRequest):
    pass


class RemoteIpCheckTestResult(BaseModel):
    """One check run now: a state and a fixed message, no address."""
    configured: bool
    state: RemoteHealthState
    message: str


class JobRecord(BaseModel):
    """One job's cross-process record (read from the
    job_records mirror) -- the last status this app
    knows about, from any process, not necessarily the current one (see
    job_records' own "no resume" limitation)."""
    job_id: str
    status: str
    progress: Optional[float] = None
    message: str = ""
    error: Optional[str] = None
    description: Optional[str] = None
    gpu_touching: bool = False
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    updated_at: float
    # A redacted, allowlisted projection of the job's result dict
    # (jobs/job_results.project_result) plus a normalised outcome
    # (ok | failed | cancelled | interrupted | partial | kept_existing), so a
    # "done" job that actually failed or was cancelled does not look like a
    # success.
    result: Optional[Dict[str, Any]] = None
    outcome: Optional[str] = None
    outcome_message: Optional[str] = None
    # Still queued/running on record, but no owner has heartbeated it for
    # 15 minutes (server clock): left behind by a process that died.
    stale: bool = False
    # Running here, but no progress update for a while (advisory; the state
    # is unchanged). Distinct from `stale`, which is about a dead owner.
    stalled: bool = False
    # Cancel was heard over a minute ago and the worker still runs: the
    # Force stop button's condition (job_force_stop.can_force_stop).
    can_force_stop: bool = False
    # The caller started this job or it runs on the caller's title (auth
    # off and the local owner: every job).
    # Server-computed from the caller's session; true only where the caller
    # may also cancel it (admins may cancel every job).
    owned_by_me: bool = False
    # The title a drama-scoped job runs on, and a fixed-vocabulary label for
    # what it does (jobs/job_results.JOB_KIND_BY_PREFIX), so clients
    # never parse job ids. Only set for jobs the caller may already see.
    drama_id: Optional[int] = None
    kind: Literal["transcribe", "translate", "align", "dub", "export", "review",
                  "import", "other"] = "other"
    # The page a job belongs to (services/jobs_service.job_page), so a job
    # with no title can still link somewhere. A page name only; None when
    # the id names no page.
    page: Optional[Literal["title", "sources", "discover", "live", "settings",
                           "diagnostics"]] = None


class JobListResponse(BaseModel):
    items: List[JobRecord]
    count: int


class SettingsPreferences(TimingPreferences):
    """Persisted PC-side preferences. Paths are paths only: a cookies file's contents are never
    read or returned. The four paths are returned only to the PC itself;
    any other caller gets "" there and only the *_configured booleans."""
    default_engine: str
    default_locale: str
    default_style_note: str
    scene_aware_batches: bool
    blocked_phrases: str = ""
    comic_glossary_custom: str = ""
    scanlate_chapter_brief: bool = True
    scanlate_page_image: bool = True
    scanlate_cast_pictures: bool = True
    scanlate_sfx_gloss: bool = False
    quick_read_cover_pages: str = ""
    scanlate_match_text_color: bool = True
    scanlate_rect_layout: bool = False
    scanlate_hisam_erase: bool = True
    scanlate_ja_reader: str = "auto"
    scanlate_detector: str = "auto"
    episode_brief: bool = True
    stream_plain_prompt: bool = True
    ollama_cloud_default: bool = False
    translate_reply_guard: str = "auto"
    novel_parallel_chapters: int = 3
    claude_reasoning: str = "default"
    openai_reasoning: str = "less"
    translate_alignment_check: bool = True
    episode_summary_engine: str
    monthly_cap_usd: Optional[float] = None
    spend_warning_usd: float = 20.0
    confirm_paid_run_usd: float = 0.0
    narration_pace: float = 0.9
    max_upload_mb: int = 20480
    member_upload_mb: int = 1024
    ollama_num_ctx_override: int
    openai_compatible_model: str = ""
    keep_free_vram_gb: float = 0.0
    keep_free_ram_gb: float = 0.0
    gpu_guard: bool = True
    second_hearing: bool = False
    gpu_guard_temp_c: int = 85
    gpu_guard_stop_minutes: int = 2
    whisper_model_path: str
    ocr_backend: str
    speaker_model: str
    tesseract_cmd: str
    cookies_browser: Optional[str] = None
    cookies_file: str
    lncrawl_cmd: str = ""
    whisper_model_path_configured: bool = False
    tesseract_cmd_configured: bool = False
    cookies_file_configured: bool = False
    lncrawl_cmd_configured: bool = False


class OcrBackendStatus(BaseModel):
    installed: bool
    reason: Optional[str] = None
    package: Optional[str] = None


class SettingsChoices(BaseModel):
    engines: List[str]
    locales: List[str]
    summary_engines: List[str]
    ocr_backends: List[str]
    ocr_backend_status: Dict[str, OcrBackendStatus] = {}
    cookie_browsers: List[str]


class SettingsOverview(BaseModel):
    """Non-secret settings snapshot -- engine_keys
    reports only whether a key/endpoint is configured, never its value
    (keys are server-side only). endpoints carries a server's
    URL only when it has no userinfo,
    query or fragment (settings_service.validate_endpoint_url)."""
    engine_keys: dict[str, bool]
    gpu_limit_enabled: bool
    gpu_max_parallel: int = 1
    notify_on_completion: bool
    # False when Baihe runs as the boot service (Session 0): a pop-up has no desktop to show on.
    desktop_popups: bool = True
    use_gpu: bool = False
    gemini_free_tier: bool = False
    bulk_auto_resume: bool = False
    offer_provider_models: bool = False
    # On and not lapsed (settings_service.remote_uploads_on).
    remote_uploads: bool = False
    # When it was turned on (Unix seconds); None while off.
    remote_uploads_since: Optional[float] = None
    remote_uploads_auto_off: bool = False
    preferences: SettingsPreferences
    endpoints: Dict[str, Optional[str]]
    # Whether the saved OpenAI-compatible server counts as free; None without one.
    openai_compatible_free: Optional[bool] = None
    # On this PC or the home network. Not the same as free: Ollama there can pass a model on to its paid cloud.
    openai_compatible_at_home: bool = False
    # BAIHE_MAX_UPLOAD_MB set: it wins over preferences.max_upload_mb.
    upload_max_mb_from_env: bool = False
    effective_upload_max_mb: int = 20480
    monthly_cap_env_usd: float = 0.0
    effective_monthly_cap_usd: float = 0.0
    # Full month vs what the cap counts since an active reset (UTC ISO time).
    month_spend_usd: float = 0.0
    month_unpriced_calls: int = 0  # price unknown, so not in month_spend_usd
    # The part of month_spend_usd that came with titles imported from a backup.
    month_spend_imported_usd: float = 0.0
    month_spend_counted_usd: float = 0.0
    month_spend_reset_at: Optional[str] = None
    choices: SettingsChoices


class MonthSpendStatus(BaseModel):
    month_spend_usd: float
    month_unpriced_calls: int = 0
    month_spend_imported_usd: float = 0.0
    month_spend_counted_usd: float
    month_spend_reset_at: Optional[str] = None


class MonthCounterResetResult(BaseModel):
    """POST reset or undo: month spend figures before and after. Numbers and
    a timestamp only."""
    before: MonthSpendStatus
    after: MonthSpendStatus


class SettingsUpdateRequest(TimingPreferencesUpdate):
    """Non-secret Settings writes (preferences). Unknown fields are rejected; keys and endpoint URLs
    are never accepted here (they have their own guarded routes).
    settings_service.set_settings re-validates every value. For
    monthly_cap_usd, null clears the saved cap (the .env value applies)."""
    model_config = ConfigDict(extra="forbid")
    gpu_limit_enabled: Optional[StrictBool] = None
    gpu_max_parallel: Optional[StrictInt] = None  # clamped to 1..4
    notify_on_completion: Optional[StrictBool] = None
    use_gpu: Optional[StrictBool] = None
    gemini_free_tier: Optional[StrictBool] = None
    bulk_auto_resume: Optional[StrictBool] = None
    offer_provider_models: Optional[StrictBool] = None
    remote_uploads: Optional[StrictBool] = None
    remote_uploads_auto_off: Optional[StrictBool] = None
    default_engine: Optional[StrictStr] = Field(None, max_length=40)
    default_locale: Optional[StrictStr] = Field(None, max_length=8)
    default_style_note: Optional[StrictStr] = Field(None, max_length=2000)
    scene_aware_batches: Optional[StrictBool] = None
    blocked_phrases: Optional[StrictStr] = Field(None, max_length=4000)
    comic_glossary_custom: Optional[StrictStr] = Field(None, max_length=12000)
    scanlate_chapter_brief: Optional[StrictBool] = None
    scanlate_page_image: Optional[StrictBool] = None
    scanlate_cast_pictures: Optional[StrictBool] = None
    scanlate_sfx_gloss: Optional[StrictBool] = None
    quick_read_cover_pages: Optional[StrictStr] = Field(None, max_length=60)
    scanlate_match_text_color: Optional[StrictBool] = None
    scanlate_rect_layout: Optional[StrictBool] = None
    scanlate_hisam_erase: Optional[StrictBool] = None
    scanlate_ja_reader: Optional[StrictStr] = Field(None, max_length=40)
    scanlate_detector: Optional[StrictStr] = Field(None, max_length=40)
    episode_brief: Optional[StrictBool] = None
    stream_plain_prompt: Optional[StrictBool] = None
    ollama_cloud_default: Optional[StrictBool] = None
    translate_reply_guard: Optional[StrictStr] = Field(None, max_length=40)
    novel_parallel_chapters: Optional[StrictInt] = None  # clamped to 1..3
    claude_reasoning: Optional[StrictStr] = Field(None, max_length=40)
    openai_reasoning: Optional[StrictStr] = Field(None, max_length=40)
    translate_alignment_check: Optional[StrictBool] = None
    episode_summary_engine: Optional[StrictStr] = Field(None, max_length=40)
    monthly_cap_usd: Optional[Union[StrictInt, StrictFloat]] = None
    spend_warning_usd: Optional[Union[StrictInt, StrictFloat]] = None
    confirm_paid_run_usd: Optional[Union[StrictInt, StrictFloat]] = None
    narration_pace: Optional[Union[StrictInt, StrictFloat]] = None
    max_upload_mb: Optional[StrictInt] = None
    member_upload_mb: Optional[StrictInt] = None
    ollama_num_ctx_override: Optional[StrictInt] = None
    openai_compatible_model: Optional[StrictStr] = Field(None, max_length=100)
    keep_free_vram_gb: Optional[Union[StrictInt, StrictFloat]] = None
    keep_free_ram_gb: Optional[Union[StrictInt, StrictFloat]] = None
    gpu_guard: Optional[StrictBool] = None
    second_hearing: Optional[StrictBool] = None
    gpu_guard_temp_c: Optional[StrictInt] = None
    gpu_guard_stop_minutes: Optional[StrictInt] = None
    whisper_model_path: Optional[StrictStr] = Field(None, max_length=1024)
    ocr_backend: Optional[StrictStr] = Field(None, max_length=40)
    speaker_model: Optional[StrictStr] = Field(None, max_length=40)
    tesseract_cmd: Optional[StrictStr] = Field(None, max_length=1024)
    cookies_browser: Optional[StrictStr] = Field(None, max_length=40)
    cookies_file: Optional[StrictStr] = Field(None, max_length=1024)
    lncrawl_cmd: Optional[StrictStr] = Field(None, max_length=1024)


class JobQueuePosition(BaseModel):
    job_id: str
    # 1 = the next to start.
    position: int


class JobQueueSummary(BaseModel):
    # Which line the positions are in: only GPU jobs wait.
    lane: Literal["gpu"]
    # Everyone's jobs, as counts only.
    running: int
    waiting: int
    # The caller's own waiting jobs (owned_by_me), next first.
    mine: List[JobQueuePosition]


class QuickReadRun(BaseModel):
    run_id: str
    site: str
    chapter: str
    pages_received: int
    pages_left: int
    running_seconds: int


class QuickReadRecent(BaseModel):
    run_id: str
    site: str
    chapter: str
    pages_received: int
    pages_stopped: int
    pages_cached: int = 0
    paid_calls: int = 0
    cost_usd: Optional[float] = 0.0  # None: price unknown
    status: Literal["done", "stopped"]
    reason: str
    ended_seconds_ago: int


class QuickReadRunList(BaseModel):
    items: List[QuickReadRun]
    count: int
    recent: List[QuickReadRecent] = []


class QuickReadDropResult(BaseModel):
    dropped_runs: int
    dropped_pages: int


class JobCancelResult(BaseModel):
    job_id: str
    cancel_requested: bool
    status: str


class JobForceStopResult(BaseModel):
    job_id: str
    force_stopped: bool
    status: str
    # The worker thread cannot be killed: true while it is still finishing,
    # in which case the job id cannot be started again until it ends.
    worker_still_running: bool


class JobDeleteResult(BaseModel):
    job_id: str
    deleted: bool


class JobsClearFinishedResult(BaseModel):
    deleted_count: int


class ArtifactInfo(BaseModel):
    name: str
    size: int
    kind: str


class EngineKeySetRequest(BaseModel):
    """Write-only engine key. `value` is a secret:
    it is never echoed back and validation errors never include it."""
    model_config = ConfigDict(extra="forbid")
    value: str = Field(..., repr=False)
    confirm: StrictBool = False


class EngineKeyClearRequest(ConfirmRequest):
    pass


class EngineKeyResult(BaseModel):
    engine: str
    configured: bool


class EndpointUrlSetRequest(BaseModel):
    """The Ollama URL or the OpenAI-compatible server's address. An
    http(s) URL with no userinfo, query or fragment."""
    model_config = ConfigDict(extra="forbid")
    url: str = Field(..., max_length=300)
    confirm: StrictBool = False


class EndpointUrlResult(BaseModel):
    name: str
    url: Optional[str] = None
    configured: bool
    # The key belonged to the server that was replaced or cleared.
    key_removed: bool = False
