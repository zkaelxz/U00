import { safeDetail } from '../../components/errorMessages'
import { isRecord, pickDraft, readDraft } from '../../hooks/useStageDraft'
import type { TranscribeConfig, TranscribeConfigUpdate, TranscribeRunStart } from '../../types/workspace'
import { browserStorage } from '../../hooks/usePersistedState'

// Pure client-side checks for the Source/Transcribe stage. The server
// re-validates everything; these only save a round trip and mirror
// services/media_upload_service.py and services/transcribe_service.py.

// tests/test_frontend_limit_parity.py keeps both lists equal to media_upload_service's.
export const AUDIO_EXTENSIONS = ['.mp3', '.wav', '.m4a', '.flac', '.ogg']
const VIDEO_EXTENSIONS = ['.mp4', '.mkv', '.mov', '.webm']
export const UPLOAD_EXTENSIONS = [...AUDIO_EXTENSIONS, ...VIDEO_EXTENSIONS]

export const isVideoFile = (name: string) => VIDEO_EXTENSIONS.some((e) => name.toLowerCase().endsWith(e))

// Audio replaces the title's media as a whole: the server unnames the old video too.
export const UPLOAD_SETS_VIDEO_ASIDE =
  "Uploading audio also sets the current video aside (kept in this title's folder), so the title will have no source video for Review or video export."
export const URL_SETS_VIDEO_ASIDE =
  "This link will give audio only, so it also sets the current video aside (kept in this title's folder). The title will have no source video for Review or video export."
export const SWITCHES_FROM_BURNED_IN =
  ' It also switches this title from reading burned-in subtitles to transcribing the audio.'

// A direct link to an audio file is installed as audio only even with Audio only off
// (services/url_media_service.py); the server reads the extension of the URL path.
export function isDirectAudioUrl(url: string): boolean {
  return directExtension(url, AUDIO_EXTENSIONS)
}

// A plain link to an audio or video file: downloaded without yt-dlp (url_media_service.direct_media_ext).
export function isDirectMediaUrl(url: string): boolean {
  return directExtension(url, UPLOAD_EXTENSIONS)
}

function directExtension(url: string, extensions: string[]): boolean {
  let path: string
  try {
    path = new URL(url.trim()).pathname
  } catch {
    return false
  }
  const name = path.slice(path.lastIndexOf('/') + 1)
  const dot = name.lastIndexOf('.')
  return dot > 0 && extensions.includes(name.slice(dot).toLowerCase())
}

// The target of the "Raise the upload limit" button.
export const UPLOAD_LIMIT_SETTINGS_HREF = '#/settings?section=uploads'

export function isUploadLimitProblem(message: string): boolean {
  return message.includes('upload limit')
}

export function checkUploadFile(name: string, sizeBytes: number, maxMb: number): string | null {
  const dot = name.lastIndexOf('.')
  const ext = dot >= 0 ? name.slice(dot).toLowerCase() : ''
  if (!UPLOAD_EXTENSIONS.includes(ext)) {
    return `That file type is not supported. Use one of: ${UPLOAD_EXTENSIONS.join(' ')}.`
  }
  if (sizeBytes <= 0) return 'That file is empty.'
  if (sizeBytes > maxMb * 1024 * 1024) return `That file is larger than the ${maxMb} MB upload limit.`
  return null
}

// A phone's upload link is usually the slow side, so a big file warns before it starts. The
// speed is a typical home connection, not a measurement, hence "about" and a high-ish threshold.
const TYPICAL_UPLOAD_MBPS = 10
const SLOW_UPLOAD_MINUTES = 10

export function uploadMinutes(sizeBytes: number, mbps = TYPICAL_UPLOAD_MBPS): number {
  return Math.ceil((sizeBytes * 8) / (mbps * 1_000_000) / 60)
}

export function slowUploadHint(sizeBytes: number): string | null {
  const minutes = uploadMinutes(sizeBytes)
  if (minutes < SLOW_UPLOAD_MINUTES) return null
  return `This may take about ${minutes} minutes on a typical home connection. Keep this page open and the screen on, or use Wi-Fi.`
}

// Time left from the speed so far: a measurement, shown only after a few seconds of data.
export function remainingSeconds(sent: { loaded: number; total: number }, elapsedMs: number): number | null {
  if (elapsedMs < 5000 || sent.loaded <= 0 || sent.loaded >= sent.total) return null
  return Math.ceil(((sent.total - sent.loaded) / sent.loaded) * (elapsedMs / 1000))
}

// Keep in sync with MIN_SILENCE_MS_MIN/MAX in core.py; the default is services/transcribe_service.py _DEFAULT_TUNING.
export const MIN_SILENCE_MS_MIN = 100
export const MIN_SILENCE_MS_MAX = 3000
export const MIN_SILENCE_MS_DEFAULT = 1000

// Keep in sync with MIN_WORD_GAP_SECONDS (default) and its _MIN/_MAX in segment_splitting.py.
export const MIN_PAUSE_SEC_DEFAULT = 0.35
export const MIN_PAUSE_SEC_MIN = 0.1
export const MIN_PAUSE_SEC_MAX = 2.0

// Defaults of the other tuning knobs (same _DEFAULT_TUNING), shown in their hints and the summary.
export const BEAM_SIZE_DEFAULT = 5
export const VAD_THRESHOLD_DEFAULT = 0.5
export const HARDSUB_INTERVAL_DEFAULT = 0.5

// Labels match the Transcribe stage's fields.
export const RANGES = {
  beam_size: { label: 'Beam size', min: 1, max: 10, integer: true },
  min_silence_ms: { label: 'Min silence (ms)', min: MIN_SILENCE_MS_MIN, max: MIN_SILENCE_MS_MAX, integer: true },
  min_pause_sec: { label: 'Pause that can split a long line (s)', min: MIN_PAUSE_SEC_MIN, max: MIN_PAUSE_SEC_MAX, integer: false },
  vad_threshold: { label: 'Quiet-sound cutoff', min: 0.1, max: 0.9, integer: false },
  hardsub_interval_sec: { label: 'Hardsub interval (s)', min: 0.5, max: 3.0, integer: false },
} as const

export const DEFAULT_HALLUCINATION_SILENCE_SEC = 0

function rangeProblem(key: keyof typeof RANGES, v: number): string | null {
  const r = RANGES[key]
  if (!Number.isFinite(v) || v < r.min || v > r.max || (r.integer && !Number.isInteger(v))) {
    return `${r.label} must be ${r.integer ? 'a whole number ' : ''}between ${r.min} and ${r.max}.`
  }
  return null
}

// The problem with one number field's text as typed, so it shows under the input instead of only on Save.
// A blank field is not a problem yet: nothing has been typed.
export function rangeFieldError(key: keyof typeof RANGES, raw: string): string | null {
  return raw.trim() === '' ? null : rangeProblem(key, Number(raw))
}

// Returns the first out-of-range knob as a sentence, or null when valid.
export function validateConfig(update: TranscribeConfigUpdate): string | null {
  for (const key of Object.keys(RANGES) as (keyof typeof RANGES)[]) {
    const v = update[key]
    if (v === undefined) continue
    const problem = rangeProblem(key, v)
    if (problem) return problem
  }
  const h = update.hallucination_silence_sec
  if (h !== undefined && (!Number.isFinite(h) || (h !== 0 && (h < 0.5 || h > 10)))) {
    return 'Skip invented text over silence must be 0 (off) or between 0.5 and 10 seconds.'
  }
  return null
}

// Blank means "not set" (undefined); anything else must be a whole number in range.
export function parseExpectedSpeakers(raw: string): number | undefined | null {
  if (raw.trim() === '') return undefined
  const n = Number(raw)
  return Number.isInteger(n) && n >= 0 && n <= 20 ? n : null
}

interface ParsedSpeakerHints {
  expected?: number
  min?: number
  max?: number
}

// Exact count (0-20, blank or 0 = auto) or a min/max range (each 1-20,
// either may be blank), mirroring diarize.validate_speaker_hints.
// Returns the parsed hints, or a plain-English problem string.
export function parseSpeakerHints(expectedRaw: string, minRaw: string, maxRaw: string): ParsedSpeakerHints | string {
  const expected = parseExpectedSpeakers(expectedRaw)
  if (expected === null) return 'Expected speakers must be a whole number from 0 to 20.'
  const bound = (raw: string): number | undefined | null => {
    if (raw.trim() === '') return undefined
    const n = Number(raw)
    return Number.isInteger(n) && n >= 1 && n <= 20 ? n : null
  }
  const min = bound(minRaw)
  const max = bound(maxRaw)
  if (min === null || max === null) return 'Min and max speakers must be whole numbers from 1 to 20.'
  if (min !== undefined && max !== undefined && min > max) return "Min speakers can't be more than max speakers."
  if (expected && (min !== undefined || max !== undefined)) {
    return 'Use either an exact speaker count or a min/max range, not both.'
  }
  return { expected, min, max }
}

// A run option the server refuses, tied to the field to highlight.
export type RunField = 'alignment_method' | 'asr_backend_choice' | 'speakers'
export interface RunFieldProblem {
  field: RunField
  message: string
}

// Mirrors transcribe_service.validate_transcribe_options: option pairs the
// server refuses for this drama's mode, caught before a round trip.
export function runOptionProblem(
  mode: string | undefined,
  alignment: string,
): RunFieldProblem | null {
  if (mode === 'whisper' && alignment === 'qwen3_forced_align') {
    return {
      field: 'alignment_method',
      message: 'Qwen3 forced alignment needs a transcript to align, but this title transcribes with Whisper alone. Pick Whisper (diff) or supply a transcript.',
    }
  }
  return null
}

// A 422 whose own sentence names an option: the field to highlight, with that
// sentence (only fixed server sentences; anything path- or key-like is dropped).
export function runProblemFromError(err: unknown): RunFieldProblem | null {
  const e = err as { code?: string; message?: string } | null
  if (!e || (e.code !== 'validation_error' && e.code !== 'invalid_input') || !e.message) return null
  const message = safeDetail(e.message)
  if (!message) return null
  if (/forced alignment/i.test(message)) return { field: 'alignment_method', message }
  if (/speakers?\b/i.test(message)) return { field: 'speakers', message }
  return null
}

// Mirrors whisper_models.DEFAULT_WHISPER_SIZE; the size list itself comes from the server (selectable_whisper_sizes).
export const DEFAULT_WHISPER_SIZE = 'large-v3'
// Used only when an older server sends no list.
const FALLBACK_SELECTABLE_SIZES = ['large-v3', 'large-v3-turbo']

/** {model: {language: reason}} from the server (whisper_models.WHISPER_LANGUAGE_RULES): the only place the rules live. */
export type WhisperExclusions = Record<string, Record<string, string>>

interface WhisperChoice {
  size: string
  /** Why the model is not selectable for the language, or null when it is. */
  reason: string | null
  /** The saved size is one the picker no longer offers: listed so the select can show it, and flagged for a one-click switch. */
  hidden?: boolean
}

export function whisperExclusionReason(exclusions: WhisperExclusions | undefined, size: string, language: string): string | null {
  return exclusions?.[size]?.[language] ?? null
}

/** Every model the picker lists for a language, each with the reason it is disabled (if it is).
 *  `selectable` is the server's list (selectable_whisper_sizes). A saved size outside it is kept, first and
 *  flagged hidden, so it stays visible and is never silently switched. */
export function whisperSizeChoices(language: string, current: string, exclusions?: WhisperExclusions, selectable?: string[]): WhisperChoice[] {
  const sizes = selectable?.length ? [...selectable] : [...FALLBACK_SELECTABLE_SIZES]
  const hidden = !sizes.includes(current)
  if (hidden) sizes.unshift(current)
  return sizes.map((size) => ({
    size,
    reason: whisperExclusionReason(exclusions, size, language),
    ...(hidden && size === current ? { hidden: true } : {}),
  }))
}

// What our benchmarks showed for turbo vs large-v3 (docs/asr-experiments.md):
// Korean slightly favoured large-v3, Chinese was mixed, Japanese was a tie.
export function whisperModelWarning(size: string, language: string): string {
  if (size !== 'large-v3-turbo') return ''
  if (language === 'ko') {
    return 'On Korean speech in our tests, large-v3 made about half a point fewer character errors than turbo, and was about twice as slow.'
  }
  if (language === 'zh') {
    return 'On Chinese our tests disagree: large-v3 was more accurate on clean speech, turbo on one clip from a title.'
  }
  return ''
}

// The Transcribe form's draft (hooks/useStageDraft, stage "transcribe"): the
// run options, the prompt override and, under `advanced`, only the Advanced
// values that differ from the saved options, so unchanged ones keep following
// the server.
export const TRANSCRIBE_DRAFT_STAGE = 'transcribe'
export const TRANSCRIBE_DRAFT_SHAPE = {
  language: '',
  script: '',
  transcriptText: '',
  runDiarize: false,
  speakers: '',
  // Speaker-count range for "Detect speakers only".
  minSpeakers: '',
  maxSpeakers: '',
  // Extra names added to the automatic Whisper prompt, and its full replacement.
  extraNames: '',
  override: '',
}

// The media picker's draft (stage "source"): which way the file comes in.
export const SOURCE_DRAFT_STAGE = 'source'
export const SOURCE_DRAFT_SHAPE = { from: 'file' }

// The "From a URL" form's draft (stage "source.url"); Replace is never kept.
export const URL_DRAFT_STAGE = 'source.url'
// videoHeight 0 is "Best available". A new key (it was maxHeight): every draft saved before
// 1080p became the default held Best available, chosen or not, so those start at 1080p.
export const DEFAULT_VIDEO_HEIGHT = 1080
export const URL_DRAFT_SHAPE = { url: '', audioOnly: false, videoHeight: DEFAULT_VIDEO_HEIGHT }
export const KEEP_LINES_NOTE =
  "Only the audio and video are replaced; the title's transcription and translation stay. Leave the link empty to use the title's own link. If the new file's length doesn't match the current one, nothing is changed."
export const SAME_LINK_REPLACE_NOTE =
  'A video or audio file that was downloaded from this same link before is deleted, not kept, when this download replaces it, because it can be downloaded again. Anything else is kept in the title\'s folder.'
export const videoQualityLabel = (height: number) => (height === 2160 ? '4K (2160p)' : `${height}p`)

// What the Transcribe form keeps with the title (language, speaker detection, names, prompt),
// as the form holds it: speaker counts as text, blank = auto.
export interface RunChoices {
  language: string
  runDiarize: boolean
  speakers: string
  minSpeakers: string
  maxSpeakers: string
  extraNames: string
  override: string
}
const RUN_CHOICE_KEYS: (keyof RunChoices)[] = ['language', 'runDiarize', 'speakers', 'minSpeakers', 'maxSpeakers', 'extraNames', 'override']
const countText = (n: number | null | undefined) => (n ? String(n) : '')

/** The choices saved on the title; `fallbackLanguage` stands in for an older server that sends none. */
export function runChoicesFromConfig(c: TranscribeConfig, fallbackLanguage: string): RunChoices {
  const r = c.run_start
  return {
    language: c.source_language ?? fallbackLanguage,
    runDiarize: r?.run_diarize ?? false,
    speakers: countText(r?.expected_speakers),
    minSpeakers: countText(r?.min_speakers),
    maxSpeakers: countText(r?.max_speakers),
    extraNames: r?.extra_names ?? '',
    override: r?.initial_prompt ?? '',
  }
}

/**
 * The form's starting choices: what the title has saved, except a field this browser's draft holds
 * an edit of. A draft value equal to the saved one it was written beside (`base`) is not an edit, so
 * a change saved from another browser or the Queue shows here instead of the old draft. A draft with
 * no base is older than that bookkeeping and counts as edited.
 */
export function mergeRunChoices(saved: RunChoices, draft: Partial<RunChoices>, base: unknown): RunChoices {
  const out = { ...saved }
  for (const key of RUN_CHOICE_KEYS) {
    const value = draft[key]
    if (value === undefined || (isRecord(base) && base[key] === value)) continue
    Object.assign(out, { [key]: value })
  }
  return out
}

/** A range the form is hiding would clash with a typed count and stop either being saved. */
export function withoutClashingRange(v: RunChoices, rangeHidden: boolean): RunChoices {
  return rangeHidden && parseExpectedSpeakers(v.speakers) ? { ...v, minSpeakers: '', maxSpeakers: '' } : v
}

/** The config fields that save the form's choices with the title; blank speaker counts clear them. */
export function runChoicesUpdate(v: RunChoices, script: string): Pick<TranscribeConfigUpdate, 'source_language' | 'chinese_script' | 'run_start'> {
  // A count that does not parse is left out here: the run itself reports it before anything starts.
  const hints = parseSpeakerHints(v.speakers, v.minSpeakers, v.maxSpeakers)
  const counts = typeof hints === 'string' ? {} : hints
  const run_start: TranscribeRunStart = {
    run_diarize: v.runDiarize,
    expected_speakers: counts.expected || null,
    min_speakers: counts.min ?? null,
    max_speakers: counts.max ?? null,
    extra_names: v.extraNames.trim(),
    initial_prompt: v.override.trim() ? v.override : '',
  }
  return { source_language: v.language, ...(v.language === 'zh' && script ? { chinese_script: script } : {}), run_start }
}

/** True when the form's choices differ from what the title has saved. */
export function runChoicesUnsaved(v: RunChoices, script: string, c: TranscribeConfig, fallbackLanguage: string): boolean {
  const saved = runChoicesFromConfig(c, fallbackLanguage)
  const next = runChoicesUpdate(v, script)
  const savedRun = runChoicesUpdate(saved, '').run_start
  return next.source_language !== saved.language
    || (!!next.chinese_script && next.chinese_script !== c.chinese_script)
    || JSON.stringify(next.run_start) !== JSON.stringify(savedRun)
}

/** The names kept on the Transcribe stage, which other prompts (Compare transcription) start from. */
export function transcribeExtraNames(dramaId: number): string {
  return pickDraft(readDraft(browserStorage(), dramaId, TRANSCRIBE_DRAFT_STAGE), TRANSCRIBE_DRAFT_SHAPE).extraNames ?? ''
}

// Values the API falls back to (services/transcribe_service.py _DEFAULT_TUNING);
// the Advanced summary lists only what differs from them.
export interface AdvancedValues {
  beam_size: string
  min_silence_ms: string
  min_pause_sec: string
  vad_threshold: string
  // Absent from older callers: reads as normal.
  sensitivity_preset?: string
  hallucination_silence_sec: string
  hardsub_interval_sec: string
  alignment_method: string
  asr_backend_choice: string
  separation_backend: string
  separate_vocals_first: boolean
  realign_long_segments: boolean
  whisper_fast_mode: boolean
  whisper_repeat_guard: boolean
  split_by_sentences: boolean
  // Absent from older callers: reads as off.
  difficult_audio?: boolean
  vocabulary_hint: boolean
  use_groq: boolean
  prompt: string
  // Absent from older callers: reads as the default.
  hardsub_ocr_backend?: string
  // Picks the hardsub OCR default; absent reads as a non-Chinese language.
  source_language?: string
}

// ocr.default_hardsub_backend: Auto for Chinese, Korean and Japanese (RapidOCR where installed), Tesseract otherwise.
export const defaultHardsubBackend = (language?: string) => (language === 'zh' || language === 'ko' || language === 'ja' ? 'auto' : 'tesseract')
// The Claude read has its own switch outside the developer options, so it is named for everyone.
const hardsubChanged = (v: AdvancedValues) => v.hardsub_ocr_backend !== 'claude' && (v.hardsub_ocr_backend ?? defaultHardsubBackend(v.source_language)) !== defaultHardsubBackend(v.source_language)

// The knobs only Developer Mode shows. Their values still ride along in every save and run.
function developerOptionsChanged(v: AdvancedValues): number {
  return [
    Number(v.beam_size) !== BEAM_SIZE_DEFAULT,
    Number(v.vad_threshold) !== VAD_THRESHOLD_DEFAULT,
    Number(v.hallucination_silence_sec) !== DEFAULT_HALLUCINATION_SILENCE_SEC,
    v.separation_backend !== 'auto',
    hardsubChanged(v),
    Number(v.hardsub_interval_sec) !== HARDSUB_INTERVAL_DEFAULT,
    v.whisper_repeat_guard,
  ].filter(Boolean).length
}

// With developerMode off the hidden knobs are not listed one by one: they collapse into a count.
export function advancedSummary(v: AdvancedValues, developerMode = true): string {
  const parts: string[] = []
  if (developerMode && Number(v.beam_size) !== BEAM_SIZE_DEFAULT) parts.push(`beam ${v.beam_size}`)
  if (Number(v.min_silence_ms) !== MIN_SILENCE_MS_DEFAULT) parts.push(`min silence ${v.min_silence_ms} ms`)
  if (Number(v.min_pause_sec) !== MIN_PAUSE_SEC_DEFAULT) parts.push(`split pause ${v.min_pause_sec} s`)
  if (developerMode && Number(v.vad_threshold) !== VAD_THRESHOLD_DEFAULT) parts.push(`VAD ${v.vad_threshold}`)
  if (v.sensitivity_preset === 'sensitive') parts.push('more sensitive')
  if (developerMode && Number(v.hallucination_silence_sec) !== DEFAULT_HALLUCINATION_SILENCE_SEC) {
    parts.push(`hallucination guard ${v.hallucination_silence_sec} s`)
  }
  if (developerMode && Number(v.hardsub_interval_sec) !== HARDSUB_INTERVAL_DEFAULT) parts.push(`hardsub every ${v.hardsub_interval_sec} s`)
  if (v.alignment_method !== 'whisper_diff') parts.push(v.alignment_method)
  if (v.asr_backend_choice !== 'whisper') parts.push(v.asr_backend_choice)
  if (developerMode && v.separation_backend !== 'auto') parts.push(`separation ${v.separation_backend}`)
  if (v.separate_vocals_first) parts.push('separate vocals')
  if (v.realign_long_segments) parts.push('realign')
  if (v.whisper_fast_mode) parts.push('fast mode')
  if (developerMode && v.whisper_repeat_guard) parts.push('repeat guard')
  if (v.difficult_audio) parts.push('difficult audio')
  if (v.vocabulary_hint) parts.push('name hint')
  if (v.use_groq) parts.push('Groq')
  if (v.hardsub_ocr_backend === 'claude') parts.push('Claude read')
  if (v.prompt.trim()) parts.push('replacement prompt')
  if (developerMode) {
    if (hardsubChanged(v)) parts.push(`hardsub OCR ${v.hardsub_ocr_backend}`)
  } else {
    const hidden = developerOptionsChanged(v)
    if (hidden) parts.push(`${hidden} developer option${hidden === 1 ? '' : 's'} changed`)
  }
  return parts.length ? parts.join(' · ') : 'defaults'
}

// Job ids a Source-stage run can be reattached to (services/transcribe_service.py,
// services/diarization_service.py, services/url_media_service.py).
export const sourceJobIds = (dramaId: number) => [
  `transcribe_${dramaId}`,
  `diarize_${dramaId}`,
  `ocrchapter_${dramaId}`,
  `extract_audio_${dramaId}`,
  `urlmedia_${dramaId}`,
]

// Chapter OCR (services/novel_attach_service.py _BACKENDS, MAX_IMAGES, _IMAGE_EXTENSIONS).
const OCR_BACKENDS: Record<string, string[]> = {
  zh: ['tesseract', 'paddle'],
  ja: ['manga_ocr', 'tesseract'],
  ko: ['tesseract'],
}
export const ocrBackendOptions = (language: string | null): string[] => OCR_BACKENDS[language ?? 'zh'] ?? ['tesseract']

const OCR_MAX_IMAGES = 200
const OCR_EXTENSIONS = ['.png', '.jpg', '.jpeg']

export function checkOcrImages(names: string[]): string | null {
  if (names.length === 0) return null
  if (names.length > OCR_MAX_IMAGES) return `Choose at most ${OCR_MAX_IMAGES} images.`
  const bad = names.find((n) => !OCR_EXTENSIONS.includes(n.slice(n.lastIndexOf('.')).toLowerCase()))
  return bad ? `${bad}: only PNG or JPG images are supported.` : null
}

/** The title's saved link as the URL field's starting value. A link cut to "/" or "/watch" (its query gone) names no
 *  page to download, so it gives "". */
export function startingLink(own: string | null | undefined): string {
  try {
    const u = new URL(own ?? '')
    if (!/^https?:$/.test(u.protocol)) return ''
    return u.search || !['/', '/watch'].includes(u.pathname) ? u.href : ''
  } catch {
    return ''
  }
}
