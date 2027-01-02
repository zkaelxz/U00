import type { components } from '../api/generated/schema'

type Schemas = components['schemas']

export type SettingsToggleKey =
  | 'gpu_limit_enabled'
  | 'notify_on_completion'
  | 'use_gpu'
  | 'gemini_free_tier'
  | 'offer_provider_models'
  | 'remote_uploads'
  | 'remote_uploads_auto_off'

// Settings > Timing and splitting (the three sections of lib/settings_schema.py), all numbers.
// Optional here so a preferences object built before these rows existed still type-checks;
// the server always sends every one. tests/test_timing_settings.py keeps this list in step.
export interface TimingPreferences {
  sentence_split_min_silence_ms?: number
  sensitive_vad_threshold?: number
  difficult_no_speech_threshold?: number
  difficult_log_prob_threshold?: number
  qwen_vad_threshold?: number
  qwen_vad_min_silence_ms?: number
  qwen_vad_min_speech_ms?: number
  qwen_vad_pad_ms?: number
  qwen_long_vad_threshold?: number
  qwen_long_vad_min_speech_ms?: number
  qwen_long_vad_pad_ms?: number
  qwen_merge_gap_seconds?: number
  qwen_merge_gap_mixed_seconds?: number
  qwen_span_cap_seconds?: number
  qwen_span_cap_search_seconds?: number
  qwen_context_pad_seconds?: number
  qwen_long_merge_gap_seconds?: number
  qwen_long_window_seconds?: number
  qwen_long_cut_search_seconds?: number
  asmr_start_threshold?: number
  asmr_stop_threshold?: number
  speech_coverage_vad_threshold?: number
  split_max_seconds?: number
  split_max_cjk_chars?: number
  split_min_piece_seconds?: number
  split_min_piece_cjk_chars?: number
  split_min_piece_words?: number
  quick_split_seconds?: number
  realign_min_seconds?: number
  realign_pause_seconds?: number
  stock_phrase_isolation_seconds?: number
  repeat_loop_min_repeats?: number
  retime_window_pad_seconds?: number
  gap_fill_min_gap_seconds?: number
  scene_break_gap_seconds?: number
  sentence_group_gap_seconds?: number
  sentence_group_max_lines?: number
  sentence_group_max_chars?: number
  sentence_group_max_seconds?: number
}

// Persisted PC-side preferences (GET/POST /api/settings). Paths are paths
// only; a cookies file's contents never cross the API.
export interface SettingsPreferences extends TimingPreferences {
  default_engine: string
  default_locale: string
  default_style_note: string
  scene_aware_batches: boolean // translate batches start at scene breaks
  comic_glossary_custom: string // the person's own lines for the built-in comic glossary
  blocked_phrases: string // lines containing one of these are dropped from a new transcription
  stream_plain_prompt: boolean // translate stream titles with the short plain prompt
  ollama_cloud_default: boolean // a hosted Ollama model may be a default
  episode_brief: boolean // read the whole episode once before translating it in batches
  scanlate_chapter_brief: boolean // read the whole comic chapter once before translating its pages
  scanlate_page_image: boolean // send each comic page's picture with its OCR text when translating
  scanlate_cast_pictures: boolean // send the series cast's reference pictures along with that picture
  scanlate_sfx_gloss: boolean // translate sound effects into a small gloss beside the art
  quick_read_cover_pages: string // pages Quick read leaves as drawn, e.g. "1-3"
  scanlate_match_text_color: boolean // letter comic balloons in the original lettering's colour
  scanlate_rect_layout: boolean // set balloon text in one rectangle instead of following the outline
  scanlate_hisam_erase: boolean // erase comic lettering with the Hi-SAM text model (on once downloaded)
  scanlate_ja_reader: string // auto | hayai_ocr | manga_ocr | manga_ocr_ar: reader for Japanese comic pages
  scanlate_detector: string // auto | live | koharu_highres: comic balloon and text detector
  translate_reply_guard: string // auto | on | off
  novel_parallel_chapters: number // 1..3 novel chapters translated at once
  claude_reasoning: string // default | less
  openai_reasoning: string // default | less
  translate_alignment_check: boolean // flag lines whose English doesn't match the source (bge-m3 via Ollama)
  episode_summary_engine: string
  monthly_cap_usd: number | null // null: BAIHE_MONTHLY_CAP_USD from .env applies
  spend_warning_usd: number // 0: no warning bar
  narration_pace: number // 0.75..1.25, 1: as the voice speaks, default 0.9
  max_upload_mb: number // media/backup upload cap; BAIHE_MAX_UPLOAD_MB wins when set
  member_upload_mb: number // the smaller cap for a member's upload from their phone
  ollama_num_ctx_override: number // 0: sized from the prompt
  openai_compatible_model: string // '': none chosen
  keep_free_vram_gb: number // 0: off
  keep_free_ram_gb: number // 0: off
  second_hearing: boolean // hear the least sure lines a second time after a transcription
  fuse_retime: boolean // move Chinese and Japanese line starts to where the voice starts after a transcription
  gpu_guard: boolean // hold GPU jobs while the card is short of memory or hot
  gpu_guard_temp_c: number
  gpu_guard_stop_minutes: number // 0: never stop a running job
  whisper_model_path: string
  ocr_backend: string
  speaker_model: string
  tesseract_cmd: string
  cookies_browser: string | null
  cookies_file: string
  lncrawl_cmd: string
  // The four paths above come back only to the PC itself; other devices get
  // '' there and only these flags.
  whisper_model_path_configured: boolean
  tesseract_cmd_configured: boolean
  cookies_file_configured: boolean
  lncrawl_cmd_configured: boolean
}

export type PreferenceKey = keyof SettingsPreferences

export type OcrBackendStatus = Schemas['OcrBackendStatus']

interface SettingsChoices {
  engines: string[]
  locales: string[]
  summary_engines: string[]
  ocr_backends: string[]
  ocr_backend_status?: Record<string, OcrBackendStatus>
  cookie_browsers: string[]
}

export type EndpointName = 'ollama_url' | 'openai_compatible_url'

// engine_keys maps a setting name to "is a key/endpoint configured"; the
// API never returns a key, and neither does this type. endpoints carries a
// URL only when it has no user name, password, query or fragment.
export interface SettingsOverview extends Record<SettingsToggleKey, boolean> {
  engine_keys: Record<string, boolean>
  gpu_max_parallel: number // 1..4; 1 = one GPU job at a time
  remote_uploads_since?: number | null // Unix seconds the away-upload switch was turned on; null while off
  desktop_popups?: boolean // false: Baihe runs as the boot service, so a pop-up has nowhere to show
  preferences: SettingsPreferences
  endpoints: Record<EndpointName, string | null>
  openai_compatible_free: boolean | null // null: no server saved
  // On this PC or the home network. Not the same as free: Ollama there can pass a model on to its paid cloud.
  openai_compatible_at_home: boolean
  upload_max_mb_from_env: boolean // true: the environment sets the limit, the saved one is ignored
  effective_upload_max_mb: number
  monthly_cap_env_usd: number
  effective_monthly_cap_usd: number
  // Full month vs what the cap counts since an active reset (UTC ISO time).
  month_spend_usd: number
  // The part of month_spend_usd imported with titles from another library; it still counts toward the cap.
  month_spend_imported_usd?: number
  month_unpriced_calls?: number // in no dollar figure: their engine's price isn't known
  month_spend_counted_usd: number
  month_spend_reset_at: string | null
  choices: SettingsChoices
}

// The toggles plus any subset of the preferences (extra="forbid" server side).
export type SettingsUpdate = Partial<Record<SettingsToggleKey, boolean>> &
  Partial<SettingsPreferences> & { gpu_max_parallel?: number }

// Result of a write-only key set/clear: never carries the key itself.
export type EngineKeyResult = Schemas['EngineKeyResult']

export type EndpointUrlResult = Schemas['EndpointUrlResult']

export type MonthCounterResetResult = Schemas['MonthCounterResetResult']

export type SettingsSchemaRow = Schemas['SettingsSchemaRow']
