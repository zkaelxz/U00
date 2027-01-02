"""api/schemas/transcribe.py -- Transcription shapes: transcribe runs and config,
diarization, autotune, re-transcribe and live sessions.
"""

from typing import Annotated, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from services.compare_transcription_service import MAX_LINES as _COMPARE_MAX_LINES

__all__ = [
    "ClaudeReadEstimate",
    "SpeakerTime",
    "SpeakerTimeSummary",
    "DiarizationConfig",
    "DiarizationRunResult",
    "GpuRuntimeStatus",
    "SourceConfig",
    "SourceConfigUpdate",
    "TranscribeConfig",
    "TranscribeConfigUpdate",
    "TranscribeRunRequest",
    "TranscribeRunResult",
    "TranscribeRunStart",
    "AsrAdvice",
    "AsrAdviceNote",
    "AsrAdviceRequest",
    "LiveSessionStart",
    "LiveSessionStarted",
    "LiveCue",
    "LiveSessionStatus",
    "LiveNameFix",
    "LiveNameFixAdd",
    "LiveNameFixes",
    "LiveStreamRef",
    "LiveSessionSummary",
    "LiveSessionExtended",
    "LiveSessionStopped",
    "LiveChatMessage",
    "LiveChatPage",
    "LiveOllamaCheck",
    "LiveFormDefaults",
    "LiveFormOptions",
    "LiveLanguage",
    "LiveFollowTerm",
    "LiveFollowOptions",
    "LiveFollowAdd",
    "LiveFollowUpdate",
    "LiveFollow",
    "LiveFollowList",
    "LiveFollowRemoved",
    "LiveFollowCheckQueued",
    "LiveFollowCheckAll",
    "AutotuneCandidateMs",
    "AutotuneRunRequest",
    "AutotuneRunResult",
    "AutotuneCandidateScore",
    "AutotuneStatus",
    "AutotuneApplyRequest",
    "SpeechCoverageRunRequest",
    "SpeechCoverageRunResult",
    "SpeechCoverageGap",
    "SpeechCoverageSparseLine",
    "SpeechCoverageReport",
    "SpeechCoverageStatus",
    "RetranscribeLineRequest",
    "RetranscribeLineResult",
    "RetranscribeApplyRequest",
    "RetranscribeApplyResult",
    "RetranscribeResult",
    "RetimeRunRequest",
    "RetimeProposal",
    "RetimeResult",
    "RetimeApplyItem",
    "RetimeApplyRequest",
    "RetimeApplyResult",
    "CompareSelection",
    "CompareBackendOption",
    "CompareOptions",
    "CompareEstimateRequest",
    "CompareEstimate",
    "CompareRunRequest",
    "CompareRunResult",
    "CompareProposal",
    "CompareResult",
    "CompareFlagRequest",
    "CompareFlagResult",
    "CompareApplyItem",
    "CompareApplyRequest",
    "CompareApplyResult",
]


class SpeakerTime(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str
    seconds: float
    percent: float
    turns: int


class SpeakerTimeSummary(BaseModel):
    """Per-speaker share of the saved detection's turns (no paths)."""
    model_config = ConfigDict(extra="forbid")
    speakers: List[SpeakerTime]
    total_speech_seconds: float
    uncovered_seconds: Optional[float] = None


class DiarizationConfig(BaseModel):
    """Read-only Diarize-stage summary for one drama -- hf_token_configured is a boolean only, never the token value
    itself."""
    drama_id: int
    hf_token_configured: bool
    # Plain text of what stops speaker detection (no token, no pyannote), or None when it can run.
    speaker_notice: Optional[str] = None
    expected_speakers: Optional[int] = None
    # The speaker-count range the last run used, if any.
    min_speakers: Optional[int] = None
    max_speakers: Optional[int] = None
    # "cuda" or "cpu" -- where the last run's pipeline ran.
    last_device: Optional[str] = None
    audio_available: bool
    manual_speaker_count: int = 0   # hand-corrected speakers
    speaker_summary: Optional[SpeakerTimeSummary] = None   # None: no saved detection


class DiarizationRunResult(BaseModel):
    job_id: str


class SourceConfig(BaseModel):
    """Source-stage config for one drama -- config
    only (language/script/content mode/transcript mode) plus read-only
    audio/video/transcript-source presence. Never includes an upload or
    a secret."""
    drama_id: int
    source_language: str
    chinese_script: str
    content_mode: str
    has_audio_pipeline: bool
    audio_available: bool
    has_video_source: bool
    transcript_mode: str
    transcript_mode_options: List[str]
    has_raw_novel_context: bool


class SourceConfigUpdate(BaseModel):
    """All fields optional -- only what's passed is validated and
    written (a field-scoped partial update, matching db.update_drama's
    own shape)."""
    source_language: Optional[str] = None
    chinese_script: Optional[str] = None
    content_mode: Optional[str] = None
    transcript_mode: Optional[str] = None


class GpuRuntimeStatus(BaseModel):
    status: Literal["ok", "missing", "unknown"]
    reason: Optional[str] = None


class TranscribeRunStart(BaseModel):
    """The Transcribe form's run choices saved on a title (not the transcript text, which
    is never kept)."""
    run_diarize: bool = False
    expected_speakers: Optional[int] = Field(default=None, ge=0, le=20)
    min_speakers: Optional[int] = Field(default=None, ge=0, le=20)
    max_speakers: Optional[int] = Field(default=None, ge=0, le=20)
    extra_names: str = Field(default="", max_length=1000)
    initial_prompt: str = Field(default="", max_length=4000)


class TranscribeConfig(BaseModel):
    """Read-only Transcript-stage summary for one drama -- which action the
    transcribe button would run (from the source config's transcript_mode)
    plus every tuning knob's current value, falling back
    to the defaults the Transcribe stage shows."""
    drama_id: int
    transcript_mode: str
    has_audio_pipeline: bool
    audio_available: bool
    alignment_method: str
    asr_backend_choice: str
    # Set when the saved backend was removed and the default is shown instead.
    asr_backend_notice: Optional[str] = None
    whisper_size: str
    # Set when the saved model is not recommended for the title's language and the default is shown instead.
    whisper_size_notice: Optional[str] = None
    # {model: {language: reason}} for models not recommended for a language.
    whisper_exclusions: Dict[str, Dict[str, str]]
    # The sizes the picker lists (whisper_models.selectable_whisper_sizes); the API still accepts the hidden ones.
    selectable_whisper_sizes: List[str] = []
    whisper_model_cached: bool
    # Audio seconds per second of work on the last finished run of this model and device.
    measured_speed: Optional[float] = None
    # How many recent runs the measured speed is the median of (0 = none yet).
    measured_speed_runs: int = 0
    # Median seconds per stage (separate, load, decode_vad, transcribe, align) over those runs.
    measured_stage_seconds: Dict[str, float] = Field(default_factory=dict)
    # Audio seconds per second of speaker detection on this device; None until enough runs.
    measured_diarize_speed: Optional[float] = None
    measured_diarize_runs: int = 0
    # False when faster-whisper isn't installed, so a run can't start.
    whisper_installed: bool = True
    # CUDA runtime DLLs Whisper needs on the GPU: status ok / missing / unknown, with fixed-text reason.
    gpu_runtime: GpuRuntimeStatus = Field(default_factory=lambda: GpuRuntimeStatus(status="unknown"))
    # The PC's "Use GPU" setting, here because a device that cannot read Settings still needs it for the time estimate.
    use_gpu: bool = False
    beam_size: int
    min_silence_ms: int
    vad_threshold: float
    # "normal" or "sensitive" (see sensitivity_preset.py), and the threshold a run
    # actually uses: the preset lowers an untouched one.
    sensitivity_preset: str = "normal"
    effective_vad_threshold: float
    # Seconds of silence inside a segment that make Whisper skip it; 0 = off.
    hallucination_silence_sec: float
    # Shortest silence between words at which a long line may be cut.
    min_pause_sec: float
    separate_vocals_first: bool
    # False while the title follows the model's default, which the form then follows too.
    separate_vocals_chosen: bool = False
    # That default on Breeze-ASR-25 with local Whisper (GPU, separation pack and model ready); every other model's is Off.
    separates_on_breeze_by_default: bool = False
    separation_backend: str
    realign_long_segments: bool
    whisper_fast_mode: bool
    # Whisper's no-repeat and repetition-penalty decoding (off by default).
    whisper_repeat_guard: bool = False
    # Level the audio, use the sensitive detector and relax Whisper's skip rule (opt-in).
    difficult_audio: bool = False
    # Cut lines at sentence ends and word pauses instead of speech-detector pauses.
    split_by_sentences: bool = False
    # Qwen3-ASR gets a "Vocabulary: ..." hint of the title's names (off by default).
    vocabulary_hint: bool = False
    use_groq: bool
    has_video_source: bool
    hardsub_ocr_backend: str
    hardsub_interval_sec: float
    # Whisper prompt built from the series glossary and raw-novel excerpt;
    # a run with an empty initial_prompt uses this.
    auto_initial_prompt: str = ""
    source_language: str = "zh"
    chinese_script: str = "simplified"
    run_start: TranscribeRunStart = TranscribeRunStart()


class ClaudeReadEstimate(BaseModel):
    """Before a paid "Claude read" of burned-in captions: the most it can cost, every sampled frame sent."""
    model: str
    frames_at_most: int
    estimated_usd: float
    # What is left of the monthly cap (or the member's own limit); None when neither applies.
    cap_left_usd: Optional[float] = None
    fits_cap: bool = True


class TranscribeConfigUpdate(BaseModel):
    """All fields optional -- only what's passed is validated and
    written."""
    whisper_size: Optional[str] = None
    alignment_method: Optional[str] = None
    asr_backend_choice: Optional[str] = None
    beam_size: Optional[int] = None
    min_silence_ms: Optional[int] = None
    vad_threshold: Optional[float] = None
    sensitivity_preset: Optional[str] = None
    hallucination_silence_sec: Optional[float] = None
    min_pause_sec: Optional[float] = None
    separate_vocals_first: Optional[bool] = None
    # True when the user set the switch in this form, so an Off sent with a Breeze pick is
    # kept; without it such an Off still follows the default (an untouched stale tab).
    separate_vocals_touched: bool = False
    separation_backend: Optional[str] = None
    realign_long_segments: Optional[bool] = None
    whisper_fast_mode: Optional[bool] = None
    whisper_repeat_guard: Optional[bool] = None
    difficult_audio: Optional[bool] = None
    split_by_sentences: Optional[bool] = None
    vocabulary_hint: Optional[bool] = None
    use_groq: Optional[bool] = None
    hardsub_ocr_backend: Optional[str] = None
    hardsub_interval_sec: Optional[float] = None
    # The language and script the form shows, and its run choices (replaced as a whole).
    source_language: Optional[str] = None
    chinese_script: Optional[str] = None
    run_start: Optional[TranscribeRunStart] = None


class TranscribeRunRequest(BaseModel):
    """transcript_text is required (and only used) when this drama's
    transcript_mode is "have_transcript" -- it's never
    persisted server-side. tesseract_cmd is an optional, client-supplied
    path to the tesseract binary (hardsub_ocr with the "tesseract"
    backend only). The server runs it, so the run route accepts it only from
    the PC itself (403 otherwise); omitted, the path saved in Settings applies."""
    source_language: Optional[str] = None
    # "Auto (any language)": Whisper large-v3 hears the opening and the run uses what it finds
    # (source_language is then ignored); never the turbo model.
    detect_language: bool = False
    chinese_script: Optional[str] = None
    transcript_text: Optional[str] = None
    run_diarize: bool = False
    expected_speakers: Optional[int] = Field(default=None, ge=0, le=20)
    # A speaker-count range for the chained speaker detection
    # (pyannote min_speakers/max_speakers); not combined with expected_speakers.
    min_speakers: Optional[int] = Field(default=None, ge=0, le=20)
    max_speakers: Optional[int] = Field(default=None, ge=0, le=20)
    # Non-empty: replaces the automatic prompt entirely. Empty: the server
    # builds glossary names + extra_names + raw-novel excerpt.
    initial_prompt: str = ""
    extra_names: str = Field("", max_length=1000)
    tesseract_cmd: Optional[str] = None
    # Hear the audio only from this many seconds on (skips a long intro). Lines before it are
    # not made, and a supplied transcript or on-screen-text run ignores it.
    start_at_seconds: float = Field(default=0.0, ge=0, le=86400)


class AsrAdviceRequest(BaseModel):
    """The choices on the Transcribe form (or a finished run's recorded settings), sent as query
    parameters: a read-only question, so it is a GET."""
    language: str = Field("", max_length=16)
    media_type: str = Field("", max_length=32)
    asr_backend: str = Field("whisper", max_length=32)
    whisper_size: str = Field("", max_length=32)
    separate_vocals_first: bool = False
    whisper_fast_mode: bool = False
    use_groq: bool = False
    has_transcript: bool = False
    alignment_method: str = Field("", max_length=32)
    use_gpu: Optional[bool] = None
    # False for a run that already finished: what is installed now says nothing about it.
    check_environment: bool = True


class AsrAdviceNote(BaseModel):
    id: str
    severity: Literal["tip", "warn", "blocked"]
    text: str
    # Plain setting changes (config field -> value), or None when the fix is not one.
    fix: Optional[Dict[str, Union[str, bool]]] = None


class AsrAdvice(BaseModel):
    notes: List[AsrAdviceNote]


class TranscribeRunResult(BaseModel):
    job_id: str


# ---------------------------------------------------------------------------
# Live capture (polling) -- /api/live/sessions
# ---------------------------------------------------------------------------
class LiveSessionStart(BaseModel):
    """Keys are resolved server-side; no browser cookies over the API.
    Numbers are clamped to the service's ranges (segment 3-60 s, overlap
    0-8 s and at most half the segment, max_minutes 1-240)."""
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=2000)
    source_language: str = Field("zh", max_length=5, description="A language code, or auto to detect it chunk by chunk.")
    auto_languages: Optional[List[str]] = Field(
        None, max_length=5, description="With source_language auto: the languages it may hear, at least two (None = all).")
    whisper_size: str = Field("small", max_length=32)
    segment_seconds: float = 10
    overlap_seconds: float = 3
    engine: Optional[str] = Field(None, max_length=40,
                                  description="None = Ollama on this PC, never the Settings default engine.")
    model: Optional[str] = Field(None, max_length=100)
    max_minutes: Optional[float] = Field(60, description="None = no limit: captions until the stream ends.")
    use_gpu: StrictBool = False
    reply_without_thinking: StrictBool = Field(
        True, description="Ask engines that can switch reasoning off (Ollama, DeepSeek) to do so.")
    delayed_player: StrictBool = Field(
        False, description="Also record a rolling copy of the picture and sound for the page's "
                           "own player, so the picture can be held back on a stream the embed cannot rewind.")
    player_height: Literal[360, 480, 720, 1080] = Field(
        480, description="With delayed_player: the tallest picture to record, in pixels.")
    read_chat: StrictBool = Field(
        False, description="YouTube links only: also read the stream's live chat and translate it.")
    spend_limit_usd: float = Field(
        2.0, description="A paid engine with no monthly cap set: the session stops once its "
                         "translations cost this much (clamped to 0.10-100).")
    glossary_drama_id: Optional[StrictInt] = Field(
        None, ge=1, le=2**62,
        description="A title whose glossary and language packs the translation may use (read-only).")
    series_id: Optional[StrictInt] = Field(
        None, ge=1, le=2**62, description="Instead of a title: a series whose glossary, and the packs of its newest title "
                          "with a pack choice, the translation may use (read-only). Not with glossary_drama_id.")


class LiveLanguage(BaseModel):
    code: str
    label: str


class LiveFormDefaults(BaseModel):
    source_language: str
    whisper_size: str
    segment_seconds: float
    overlap_seconds: float
    max_minutes: float
    player_height: int
    spend_limit_usd: float = 2.0


class LiveFormOptions(BaseModel):
    """What the Live form offers and starts on: the values Start checks against."""
    languages: List[LiveLanguage]
    whisper_sizes: List[str]
    # {size: {language: reason}} for the pairs Start refuses (whisper_models.WHISPER_LANGUAGE_RULES).
    whisper_exclusions: Dict[str, Dict[str, str]]
    segment_range: List[float]
    overlap_range: List[float]
    max_minutes_range: List[float]
    max_url_len: int
    player_heights: List[int]
    default_engine: str
    default_model: Optional[str] = None
    thinking_switch_engines: List[str]
    # {language: model} the form starts on for that language, only for models already downloaded.
    language_whisper_defaults: Dict[str, str] = {}
    # {language: {segment_seconds, overlap_seconds}} the form starts on instead of `defaults` for that language.
    language_chunk_defaults: Dict[str, Dict[str, float]] = {}
    spend_limit_range: List[float] = [0.1, 100.0]
    # True when a monthly cap is set: it bounds every session, so the per-session limit does not apply.
    monthly_cap_set: bool = False
    defaults: LiveFormDefaults


class LiveOllamaCheck(BaseModel):
    ok: bool
    model: str
    message: Optional[str] = None


class LiveSessionStarted(BaseModel):
    session_id: str
    # True: this stream was already being captioned, so the caller watches that session.
    joined: bool = False
    # Only with joined: whether the session being joined runs Whisper on the GPU.
    gpu: Optional[bool] = None


class LiveCue(BaseModel):
    id: int
    start: float
    end: float
    text: str
    translated: str
    translation: str   # pending | done | failed | skipped | cancelled


class LiveStreamRef(BaseModel):
    kind: str   # youtube | twitch-video | twitch-channel
    id: str     # the video id, or the Twitch channel name


class LiveNameFix(BaseModel):
    source: str
    english: str


class LiveSessionStatus(BaseModel):
    session_id: str
    status: str   # queued | running | done | error | cancelled
    message: str
    # Why the session ended itself (monthly cap reached, repeated translation
    # failures); also the message once it has. None for an ordinary session.
    stop_reason: Optional[str] = None
    engine: Optional[str] = None
    model: Optional[str] = None
    progress: float
    notes: List[str] = []   # newest last: skipped chunks, catching up
    segment_seconds: int = 0
    # The stream's language as Start was given it (core.SOURCE_LANGUAGES), for the lines' lang.
    source_language: Optional[str] = None
    # Seconds from the first word of the newest captioned chunk to its translation.
    lag_seconds: float = 0.0
    # Rolling median of a chunk's wait + Whisper + translate-queue wait + translate.
    processing_seconds: float = 0.0
    translations_skipped: int = 0   # lines shown untranslated to keep up
    translate_queue: int = 0
    chunks_measured: int = 0
    # Chunk joins done by the exact text match, and by the rougher time rule when the two hearings of the overlap disagreed.
    overlap_matched: int = 0
    overlap_fallback: int = 0
    # Which try at reconnecting a broken stream is under way; 0 while connected.
    reconnect_attempt: int = 0
    # Whether this session records a delayed copy, and once its playlists have segments to play.
    delayed_player: bool = False
    player_ready: bool = False
    # The delayed player stopped (the stream broke) and is not recording; the page shows the embed.
    player_stopped: bool = False
    # Whether this session reads the stream's chat (GET .../chat has the messages).
    chat: bool = False
    # The video the session follows, for another device to show it; never the link itself.
    stream: Optional[LiveStreamRef] = None
    # Names fixed during the stream (POST .../names), oldest first.
    name_fixes: List[LiveNameFix] = []
    can_fix_names: bool = False
    # Whether this caller may also save a fix into the glossary the session was started with.
    has_glossary: bool = False
    # Until the time limit stops a running session; None without a limit or once it stopped.
    time_left_seconds: Optional[int] = None
    # Whether this caller may move that limit (POST .../extend).
    can_extend: bool = False
    # What this session's translations (chat included) have cost so far; only for its starter, and
    # None on a free engine or one whose price Baihe can't count.
    spent_usd: Optional[float] = None
    cues: List[LiveCue]
    next_index: int


class LiveNameFixAdd(BaseModel):
    source: str = Field(min_length=1, max_length=40)
    english: str = Field(min_length=1, max_length=80)
    save_to_glossary: bool = False


class LiveNameFixes(BaseModel):
    session_id: str
    fixes: List[LiveNameFix]


class LiveChatMessage(BaseModel):
    id: int
    author: str
    text: str
    # A Super Chat's amount as YouTube wrote it ("$5.00"); empty for an ordinary message.
    paid: str = ""
    # When the chatter sent it, epoch seconds as YouTube stamped it; 0 when the message carried none.
    sent_at: float = 0
    translation: str
    state: str   # pending | done | failed | skipped (shown as written)


class LiveChatPage(BaseModel):
    state: str   # connecting | reading | unavailable | lost | ended
    message: str
    messages: List[LiveChatMessage]
    next_id: int


class LiveSessionSummary(BaseModel):
    session_id: str
    status: str
    engine: Optional[str] = None
    model: Optional[str] = None
    cue_count: int
    # What the stream chips show: the language and the site, never the link.
    source_language: Optional[str] = None
    stream: Optional[LiveStreamRef] = None


class LiveSessionExtended(BaseModel):
    session_id: str
    time_left_seconds: int


class LiveSessionStopped(BaseModel):
    session_id: str
    stopping: bool
    # True: the session captions what it already captured, then ends; Stop again ends it at once.
    finishing: bool = False


class LiveFollowTerm(BaseModel):
    """One word in a followed channel's own list: how it reads in the stream, and what it becomes."""
    model_config = ConfigDict(extra="forbid")
    original: str = Field(max_length=30)
    translation: str = Field(max_length=40)


class LiveFollowOptions(BaseModel):
    """The Live options saved with a followed channel, used by its "Start
    Live" and (PC owner only) its automatic start. Checked like a Live start."""
    model_config = ConfigDict(extra="forbid")
    source_language: str = Field("zh", max_length=5)
    whisper_size: str = Field("small", max_length=20)
    engine: Optional[str] = Field(None, max_length=40,
                                  description="None = Ollama on this PC, as a Live start.")
    model: Optional[str] = Field(None, max_length=100)
    max_minutes: Optional[int] = Field(60, ge=1, le=240, description="None = no limit.")
    use_gpu: StrictBool = False
    glossary_drama_id: Optional[StrictInt] = Field(None, ge=1, le=2**62)
    series_id: Optional[StrictInt] = Field(None, ge=1, le=2**62)
    terms: list[LiveFollowTerm] = Field(default_factory=list, max_length=50,
                                        description="This channel's own word list, used on top of any glossary.")
    captions: Optional[Literal["fast", "balanced"]] = Field(
        None, description="None = fast, the language's default chunk length.")


class LiveFollowAdd(BaseModel):
    """A YouTube or Twitch channel link, or a bare YouTube @handle. Checks are manual unless
    auto_check (check automatically every hour) is on. mode "auto" (start
    Live automatically) is the PC owner's only and needs auto_check."""
    model_config = ConfigDict(extra="forbid")
    channel: str = Field(min_length=1, max_length=300)
    mode: Literal["notify", "auto"] = "notify"
    auto_check: StrictBool = False
    options: Optional[LiveFollowOptions] = None


class LiveFollowUpdate(BaseModel):
    """Omitted fields stay as they are."""
    model_config = ConfigDict(extra="forbid")
    mode: Optional[Literal["notify", "auto"]] = None
    auto_check: Optional[StrictBool] = None
    options: Optional[LiveFollowOptions] = None
    nickname: Optional[str] = Field(default=None, max_length=60)   # "" clears it


class LiveFollow(BaseModel):
    """No URL: `channel` is the short label ("@name", "channel/UC...")."""
    id: int
    channel: str
    channel_name: str
    nickname: str   # the account's own label for the channel; "" when none
    mode: Literal["notify", "auto"]
    auto_check: bool   # checked automatically every hour (off: manual checks only)
    options: LiveFollowOptions
    poll_minutes: int
    last_checked_at: Optional[float] = None
    state: Literal["", "live", "upcoming", "not_live", "error"]
    last_status: str   # fixed plain words
    starts_at: Optional[float] = None   # Unix seconds (UTC) of a scheduled stream
    live_now: bool
    stream_title: str   # the live or scheduled stream's title, as the site gives it
    checking: bool      # a check of this channel is queued or running
    mine: bool
    created_at: float
    avatar_url: str = ""  # channel portrait; "" until fetched


class LiveFollowList(BaseModel):
    items: List[LiveFollow]
    can_auto_start: bool


class LiveFollowRemoved(BaseModel):
    id: int
    removed: bool


class LiveFollowCheckQueued(BaseModel):
    id: int
    queued: bool


class LiveFollowCheckAll(BaseModel):
    queued: int
    skipped: int   # checked in the last minute, or already queued


# ---------------------------------------------------------------------------
# Auto-tune speech splitting + glossary from novel
# ---------------------------------------------------------------------------
AutotuneCandidateMs = Annotated[StrictInt, Field(ge=300, le=3000)]


class AutotuneRunRequest(BaseModel):
    """candidates default to whisper_transcribe.DEFAULT_AUTOTUNE_CANDIDATES_MS; 1-6
    distinct values (the service rejects duplicates)."""
    model_config = ConfigDict(extra="forbid")
    candidates: Optional[List[AutotuneCandidateMs]] = Field(None, min_length=1, max_length=6)
    initial_prompt: str = Field("", max_length=1000)
    extra_names: str = Field("", max_length=1000)


class AutotuneRunResult(BaseModel):
    job_id: str
    candidates: List[int]


class AutotuneCandidateScore(BaseModel):
    candidate_ms: int
    long_lines: int
    total_lines: int
    # Error rate against the title's corrected lines; None when it has none.
    cer: Optional[float] = None


class AutotuneStatus(BaseModel):
    """This drama's auto-tune job as held in this app session. results /
    best_candidate_ms only once status is "done". No run held: status "idle"."""
    job_id: str
    status: str
    progress: Optional[float] = None
    message: str = ""
    results: Optional[List[AutotuneCandidateScore]] = None
    best_candidate_ms: Optional[int] = None
    scored_by: Literal["cer", "long_lines"] = "long_lines"
    # Corrected lines on the title, and how many it takes before CER is used.
    reference_lines: int = 0
    reference_minimum: int = 0
    # "Auto-tune ran on the CPU because ..." after a GPU crash; None otherwise.
    device_notice: Optional[str] = None


class AutotuneApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidate_ms: AutotuneCandidateMs


# --- Re-transcribe one line ---------------
class RetranscribeLineRequest(BaseModel):
    """Optional body. Same prompt rules as TranscribeRunRequest: a non-empty
    initial_prompt replaces the automatic prompt; otherwise the server uses
    glossary names + extra_names + raw-novel excerpt."""
    model_config = ConfigDict(extra="forbid")
    initial_prompt: str = Field(default="", max_length=1000)
    extra_names: str = Field(default="", max_length=1000)


class RetranscribeLineResult(BaseModel):
    job_id: str
    drama_id: int
    line_id: int


class RetranscribeApplyRequest(BaseModel):
    """"Use this": job_id is the finished re-transcription; expected_zh and
    expected_proposed are the base_zh and proposed_zh that
    GET .../retranscribe showed. Anything else, or a line changed since the
    job started, is a 409 (nothing written)."""
    model_config = ConfigDict(extra="forbid")
    job_id: str = Field(..., min_length=1, max_length=100)
    expected_zh: str = Field(..., max_length=20000)
    expected_proposed: str = Field(..., min_length=1, max_length=2000)


class RetranscribeApplyResult(BaseModel):
    drama_id: int
    line_id: int
    zh: str


class RetranscribeResult(BaseModel):
    """A finished re-transcription's proposal for one line, raw (held in this
    API process only; gone after a restart)."""
    job_id: str
    line_id: int
    status: str
    proposed_zh: str
    base_zh: str


# --- Compare transcription (Review) -----------------------------------------
class CompareSelection(BaseModel):
    """Which lines to compare; the fields each kind reads are named in its
    comment. The server caps a run at CompareOptions.max_lines."""
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(..., pattern="^(line_ids|range|flagged|speaker|time)$")
    line_ids: Optional[List[StrictInt]] = Field(None, max_length=1000)  # line_ids
    from_number: Optional[StrictInt] = Field(None, ge=1)  # range: "from #N"
    to_number: Optional[StrictInt] = Field(None, ge=1)  # range: "to #M"
    speaker: Optional[str] = Field(None, max_length=200)  # speaker
    start_seconds: Optional[float] = Field(None, ge=0)  # time
    end_seconds: Optional[float] = Field(None, ge=0)  # time


class CompareBackendOption(BaseModel):
    id: str
    label: str
    available: bool
    reason: Optional[str] = None


class CompareOptions(BaseModel):
    has_audio: bool
    no_audio_reason: Optional[str] = None
    max_lines: int
    saved_whisper_size: str
    saved_asr_backend: str
    saved_alignment_method: str
    whisper_sizes: List[str]
    selectable_whisper_sizes: List[str] = []
    # Of whisper_sizes, the ones already downloaded: Review's re-transcribe picker offers only these.
    downloaded_whisper_sizes: List[str] = []
    source_language: str
    whisper_exclusions: Dict[str, Dict[str, str]]
    backends: List[CompareBackendOption]
    translation_engine: str
    # Why the Qwen3 forced aligner (Re-time) can't run here, or None.
    aligner_reason: Optional[str] = None


class _CompareTranslateFields(BaseModel):
    translate: StrictBool = False
    retranslate_current: StrictBool = False
    engine: Optional[str] = Field(None, max_length=50)
    model: Optional[str] = Field(None, max_length=100)
    gemini_free_tier: Optional[StrictBool] = None
    job_cost_cap_usd: Optional[float] = Field(None, ge=0)


class CompareEstimateRequest(_CompareTranslateFields):
    model_config = ConfigDict(extra="forbid")
    selection: CompareSelection


class CompareEstimate(BaseModel):
    line_count: int
    max_lines: int
    translate: bool
    estimated_usd: Optional[float] = None
    free: bool
    price_unknown: bool = False
    cap_applies: bool
    effective_cap_usd: Optional[float] = None
    monthly_refusal: bool
    estimate_above_cap: bool


class CompareRunRequest(_CompareTranslateFields):
    """whisper_size / asr_backend default to the title's saved values."""
    model_config = ConfigDict(extra="forbid")
    selection: CompareSelection
    whisper_size: Optional[str] = Field(None, max_length=50)
    asr_backend: Optional[str] = Field(None, max_length=50)
    initial_prompt: str = Field("", max_length=1000)
    extra_names: str = Field("", max_length=1000)


class CompareRunResult(BaseModel):
    job_id: str
    drama_id: int
    line_count: int


class CompareProposal(BaseModel):
    line_id: int
    number: int
    start: float
    end: float
    base_zh: str
    base_en: str
    candidate_zh: str
    current_en: str
    candidate_en: str
    translated: bool


class CompareResult(BaseModel):
    job_id: str
    proposals: List[CompareProposal]
    line_count: int
    asr_backend: Optional[str] = None
    whisper_size: Optional[str] = None
    translated: bool
    partial: bool
    cap_reached: bool
    errors: List[str]


class CompareFlagRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str = Field(..., min_length=1, max_length=100)


class CompareFlagResult(BaseModel):
    compared_count: int
    flagged_count: int
    cleared_count: int


class CompareApplyItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line_id: StrictInt = Field(..., ge=1)
    expected_base_zh: str = Field(..., max_length=20000)
    expected_candidate_zh: str = Field(..., min_length=1, max_length=2000)
    use_english: StrictBool = False
    expected_candidate_en: str = Field("", max_length=2000)


class CompareApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str = Field(..., min_length=1, max_length=100)
    items: List[CompareApplyItem] = Field(..., min_length=1, max_length=_COMPARE_MAX_LINES)


class CompareApplyResult(BaseModel):
    applied: List[int]
    skipped: List[int]


# --- Re-time with the Qwen3 aligner (Review) ---------------------------------
class RetimeRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line_ids: List[StrictInt] = Field(..., min_length=1, max_length=1000)


class RetimeProposal(BaseModel):
    line_id: int
    number: int
    base_zh: str
    start: float
    end: float
    new_start: float
    new_end: float
    uncertain: bool


class RetimeResult(BaseModel):
    job_id: str
    proposals: List[RetimeProposal]
    line_count: int
    partial: bool
    device: Optional[str] = None
    device_notice: Optional[str] = None
    errors: List[str]


class RetimeApplyItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line_id: StrictInt = Field(..., ge=1)
    expected_new_start: float
    expected_new_end: float


class RetimeApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str = Field(..., min_length=1, max_length=100)
    items: List[RetimeApplyItem] = Field(..., min_length=1, max_length=200)


class RetimeApplyResult(CompareApplyResult):
    overlapping: List[int] = []


class SpeechCoverageRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    min_gap_seconds: float = Field(default=2.0, ge=0.5, le=30.0)


class SpeechCoverageRunResult(BaseModel):
    job_id: str


class SpeechCoverageGap(BaseModel):
    """A stretch with speech and no subtitle line. raw_status: "lost_after"
    (the raw transcript has text here), "filtered" (a hallucination filter
    removed what was written here; filter_reasons says which: "repeat",
    "stock_phrase", "invented_list"), "none" (it has nothing), "unknown" (no
    raw transcript for the title)."""
    start: float
    end: float
    seconds: float
    speech_seconds: float
    raw_status: str
    raw_text: str = ""
    filter_reasons: List[str] = []
    after_line_id: Optional[int] = None
    before_line_id: Optional[int] = None


class SpeechCoverageSparseLine(BaseModel):
    """A line of 6 s or more with under 1.5 characters per second over detected speech:
    probably one line stretched over speech that was missed, which the gaps do not list."""
    start: float
    end: float
    seconds: float
    chars: int
    text: str = ""
    line_id: Optional[int] = None


class SpeechCoverageReport(BaseModel):
    audio_seconds: Optional[float] = None
    speech_seconds: Optional[float] = None
    covered_seconds: Optional[float] = None
    covered_percent: Optional[float] = None
    vad_threshold: Optional[float] = None
    min_gap_seconds: Optional[float] = None
    raw_available: bool = False
    gaps_total: int = 0
    gaps: List[SpeechCoverageGap] = []
    sparse_lines_total: int = 0
    sparse_lines: List[SpeechCoverageSparseLine] = []
    failed_reason: Optional[str] = None
    detail: Optional[str] = None


class SpeechCoverageStatus(BaseModel):
    """This title's coverage check as held in this app session; status "idle" when none."""
    job_id: str
    status: str
    progress: Optional[float] = None
    message: str = ""
    result: Optional[SpeechCoverageReport] = None
