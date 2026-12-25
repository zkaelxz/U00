/*
 * Live capture sessions (api/routers/live_routes.py, spec L-1). Status is also
 * pushed over GET /api/events (src/api/eventStream.ts); cues are read here.
 * Start needs `media.import_url` (plus `engines.paid` for a paid engine);
 * reading is `library.read`, stopping `jobs.cancel`; fixing a name is the starter's only. Sessions live in the
 * API process only: a 404 after a restart means the session is gone.
 */
import type { TranslateEngine } from '../types/translate'
import type {
  LiveChatMessage,
  LiveChatPage,
  LiveCue,
  LiveFormOptions,
  LiveNameFixAdd,
  LiveNameFixes,
  LiveOllamaCheck,
  LiveSessionStart,
  LiveSessionExtended,
  LiveSessionStarted,
  LiveSessionStatus,
  LiveSessionStopped,
  LiveSessionSummary,
} from '../types/live'
import { isActiveStatus, type JobRecord } from '../types/jobs'
import { ApiError, getJson, postJson, type Fetch } from './client'
import { describeError, MODEL_NOT_DOWNLOADED } from '../components/errorMessages'

// Ranges and choices services/live_service.py accepts (it clamps numbers). The
// form reads them from GET /api/live/options; these are what it shows until
// that answers, or if it can't.
export const LIVE_LANGUAGES = [
  { code: 'zh', label: 'Chinese' },
  { code: 'ja', label: 'Japanese' },
  { code: 'ko', label: 'Korean' },
  { code: 'id', label: 'Indonesian' },
  { code: 'th', label: 'Thai' },
]
const CHINESE_ONLY = 'Breeze-ASR-25 is a Taiwanese Mandarin model and is only for Chinese titles.'
const JAPANESE_ONLY = 'The whisper-ja 1.5B model is a Japanese fine-tune and is only for Japanese titles.'
const THAI_ONLY = 'Thonburian is a Thai fine-tune and is only for Thai titles.'
export const WHISPER_SIZES = ['tiny', 'base', 'small', 'medium', 'large-v3-turbo', 'large-v3', 'breeze-asr-25', 'ja-1.5b', 'thonburian-large-v3']
// Figures from the 5-minute Chinese streamer test in docs/asr-experiments.md
// (CPU) and the graphics-memory estimate in memory_headroom.py.
export const WHISPER_HELP =
  'The default, small, keeps up with the stream on most PCs. large-v3-turbo is slower but more accurate: on our Chinese stream test it made about 16 character errors per 100 against small\'s 23, and took about 1.5 times as long. It needs about 2.6 GB of graphics memory with Use GPU (about 2 GB of RAM without) and a 1.6 GB download the first time. medium is slower and less accurate than turbo on that test. tiny and base are faster still but rougher. large-v3 is the most accurate (about 3 GB download) and needs a GPU: on an RTX 4080 it took under 1 s for an 8 to 12 s chunk. breeze-asr-25 (Chinese streams only, about 3 GB download, needs a GPU) is what a Chinese stream starts on once it is downloaded. ja-1.5b (whisper-ja, about 3 GB download, Japanese streams only, needs a GPU) made the fewest errors on Japanese read speech in our test; its licence is not declared, so use it for personal work. thonburian-large-v3 (Thai streams only, about 3 GB download, needs a GPU) made fewer errors than large-v3 on our Thai stream test and is what a Thai stream starts on once it is downloaded; it writes text only, so each caption is timed by where speech was detected.'
export const SEGMENT_RANGE: [number, number] = [3, 60]
export const OVERLAP_RANGE: [number, number] = [0, 8]
export const MAX_MINUTES_RANGE: [number, number] = [1, 240]
export const MAX_URL_LEN = 2000
// The feed shows only the newest lines; the page keeps more
// in memory so a long session can't grow without bound.
const FEED_SHOWN = 50
const CUES_KEPT = 1000
export const POLL_MS = 2000

// What the form starts on: Ollama with its hosted default. Another engine is one pick away.
/** The picture sizes the delayed player can record (live_player.HEIGHTS). */
export const PLAYER_HEIGHTS = [360, 480, 720, 1080]
export const LIVE_DEFAULT_ENGINE = 'ollama'
// Until the server answers: the model it will start on.
export const LIVE_DEFAULT_MODEL = 'gemma4:31b-cloud'
/** What a paid engine may cost one session when no monthly cap is set (live_spend_service). */
export const SPEND_LIMIT_RANGE: [number, number] = [0.1, 100]
// Engines whose request can switch thinking off (engine_backends/thinking.py).
export const THINKING_SWITCH_ENGINES = ['deepseek', 'ollama']

export const AUTO_LANGUAGE = 'auto'

/** The languages an auto session listens for: the ticked ones when there are at least two, else every one. */
export const autoLanguageCodes = (opts: LiveFormOptions, ticked: readonly string[] = []): string[] =>
  opts.languages.map((l) => l.code).filter((c) => ticked.length >= 2 ? ticked.includes(c) : true)

/** Why `size` cannot run `language` (every ticked language with auto), or null. */
export const whisperLanguageProblem = (opts: LiveFormOptions, size: string, language: string, ticked: readonly string[] = []): string | null =>
  (language === AUTO_LANGUAGE ? autoLanguageCodes(opts, ticked) : [language])
    .map((l) => opts.whisper_exclusions?.[size]?.[l] ?? null).find((reason) => reason) ?? null

export interface LiveForm {
  url: string
  // A language code, or AUTO_LANGUAGE to detect it chunk by chunk.
  source_language: string
  // With AUTO_LANGUAGE: the languages ticked; fewer than two means all of them.
  auto_languages: string[]
  engine: string
  // '' = the engine's own default model.
  model: string
  whisper_size: string
  segment_seconds: number
  overlap_seconds: number
  // null = no limit: captions until the stream ends.
  max_minutes: number | null
  use_gpu: boolean
  reply_without_thinking: boolean
  // YouTube links only: also read the stream's chat and translate it.
  read_chat: boolean
  // Plays a delayed copy recorded on this PC instead of the stream's own embed.
  delayed_player: boolean
  // The tallest picture the delayed player records, in pixels.
  player_height: number
  // US dollars a paid engine may cost this session; only used when no monthly cap is set.
  spend_limit_usd: number
  // null = no title: the translation gets no glossary or packs, as before.
  glossary_drama_id: number | null
  // A series instead of a title; at most one of the two is set. Settings saved
  // before series could be picked have only the title id.
  series_id: number | null
}

export const DEFAULT_FORM: LiveForm = {
  url: '',
  source_language: 'zh',
  auto_languages: [],
  engine: '',
  model: '',
  whisper_size: 'small',
  segment_seconds: 10,
  overlap_seconds: 3,
  max_minutes: 60,
  use_gpu: false,
  reply_without_thinking: true,
  read_chat: false,
  delayed_player: false,
  player_height: 480,
  spend_limit_usd: 2,
  glossary_drama_id: null,
  series_id: null,
}

// The options remembered per browser (everything but the link).
export type LiveOptions = Omit<LiveForm, 'url'>

/** Sooner lines at some accuracy. Pressing it overwrites the remembered options for these keys; DEFAULT_FORM itself is unchanged. */
export const FAST_CAPTIONS: Partial<LiveOptions> = {
  segment_seconds: 4,
  overlap_seconds: 1,
  whisper_size: 'small',
  reply_without_thinking: true,
}
/** Near-real-time lines with large-v3: about 10 s end to end on a GPU, more accurate than Fast captions. Same overwrite behaviour. */
export const BALANCED_CAPTIONS: Partial<LiveOptions> = {
  segment_seconds: 8,
  overlap_seconds: 3,
  whisper_size: 'large-v3',
  reply_without_thinking: true,
}
export const LIVE_FORM_FALLBACK: LiveFormOptions = {
  languages: LIVE_LANGUAGES,
  whisper_sizes: WHISPER_SIZES,
  // The server's table (whisper_models.WHISPER_LANGUAGE_RULES) replaces this as soon as /api/live/options answers.
  whisper_exclusions: {
    'ja-1.5b': { zh: JAPANESE_ONLY, ko: JAPANESE_ONLY, id: JAPANESE_ONLY, th: JAPANESE_ONLY },
    'breeze-asr-25': { ja: CHINESE_ONLY, ko: CHINESE_ONLY, id: CHINESE_ONLY, th: CHINESE_ONLY },
    'thonburian-large-v3': { zh: THAI_ONLY, ja: THAI_ONLY, ko: THAI_ONLY, id: THAI_ONLY },
  },
  segment_range: SEGMENT_RANGE,
  overlap_range: OVERLAP_RANGE,
  max_minutes_range: MAX_MINUTES_RANGE,
  max_url_len: MAX_URL_LEN,
  player_heights: PLAYER_HEIGHTS,
  default_engine: LIVE_DEFAULT_ENGINE,
  default_model: LIVE_DEFAULT_MODEL,
  thinking_switch_engines: THINKING_SWITCH_ENGINES,
  language_whisper_defaults: {},
  language_chunk_defaults: {},
  spend_limit_range: SPEND_LIMIT_RANGE,
  monthly_cap_set: false,
  defaults: (({ source_language, whisper_size, segment_seconds, overlap_seconds, max_minutes, player_height, spend_limit_usd }) =>
    ({ source_language, whisper_size, segment_seconds, overlap_seconds, max_minutes: max_minutes ?? 60, player_height, spend_limit_usd }))(DEFAULT_FORM),
}

/** The model a stream in this language starts on when this browser has not picked one. */
export const languageWhisperDefault = (opts: LiveFormOptions, language: string): string =>
  opts.language_whisper_defaults?.[language] ?? opts.defaults.whisper_size

/** For the presets' help: what each language's model is, when already downloaded (see language_whisper_defaults). */
export const LANGUAGE_MODEL_NOTE = 'Chinese breeze-asr-25, Japanese ja-1.5b, Korean and Indonesian large-v3, Thai thonburian-large-v3'

export type CaptionPresetName = 'fast' | 'balanced'
const CAPTION_PRESETS: Record<CaptionPresetName, Partial<LiveOptions>> = { fast: FAST_CAPTIONS, balanced: BALANCED_CAPTIONS }

/** The model a caption preset runs for `language`: the one this PC has for it (the one the form starts on),
 * else the preset's all-language model. */
export const captionPresetModel = (name: CaptionPresetName, opts: LiveFormOptions, language: string): string | undefined =>
  opts.language_whisper_defaults?.[language] ?? CAPTION_PRESETS[name].whisper_size

/** Remembered options after pressing a preset. The model is left unset and the preset noted, so the model
 * follows the language until one is picked by hand. */
export const applyCaptionPreset = (prefs: Partial<StoredLiveOptions>, name: CaptionPresetName): Partial<StoredLiveOptions> => {
  const { whisper_size: _model, ...rest } = CAPTION_PRESETS[name]
  const { whisper_size: _picked, ...kept } = prefs
  return { ...kept, ...rest, caption_preset: name }
}

/** What this browser remembers: the options plus which preset, if any, set them. */
export type StoredLiveOptions = LiveOptions & { caption_preset: CaptionPresetName }

/** The form a browser starts on: the server's defaults over DEFAULT_FORM, with the model that suits `language` (the form's own language when omitted). */
export const formDefaults = (opts: LiveFormOptions, language?: string): LiveForm => ({
  ...DEFAULT_FORM, ...opts.defaults, ...opts.language_chunk_defaults?.[language ?? opts.defaults.source_language],
  whisper_size: languageWhisperDefault(opts, language ?? opts.defaults.source_language),
})

/** What a browser's remembered options keep when the settings are chosen for the viewer (a member, or another
 * device): the language and glossary, which say what is being watched, and a Balanced captions pick; engine,
 * model and chunk lengths follow the server's defaults for that language. */
export const chosenForYou = (prefs: Partial<StoredLiveOptions>): Partial<StoredLiveOptions> => {
  const kept: Partial<StoredLiveOptions> = {}
  // Balanced is the one caption choice a viewer may make: Fast is what everyone gets without it.
  if (prefs.caption_preset === 'balanced') kept.caption_preset = 'balanced'
  if (prefs.source_language !== undefined) kept.source_language = prefs.source_language
  if (prefs.glossary_drama_id !== undefined) kept.glossary_drama_id = prefs.glossary_drama_id
  if (prefs.series_id !== undefined) kept.series_id = prefs.series_id
  // Offered to everyone who holds the right, with or without the pickers.
  if (prefs.delayed_player !== undefined) kept.delayed_player = prefs.delayed_player
  if (prefs.player_height !== undefined) kept.player_height = prefs.player_height
  return kept
}

export const DEFAULT_OPTIONS: LiveOptions = (({ url: _url, ...rest }) => rest)(DEFAULT_FORM)

const SID = /^live_[0-9a-f]{32}$/
const sessionPath = (id: string) => {
  if (!SID.test(id)) throw new ApiError(404, { code: 'not_found', message: 'No such live session.' })
  return `/api/live/sessions/${id}`
}

/** No model asks about the one Start runs when none is chosen: the server decides, so the answer can't drift from it. */
export const getLiveOptions = (f?: Fetch) => getJson<LiveFormOptions>('/api/live/options', f)
/** Whether Ollama answers, so the hosted model can be reached. */
export const checkOllama = (model: string, f?: Fetch) =>
  getJson<LiveOllamaCheck>(model ? `/api/live/ollama-check?${new URLSearchParams({ model })}` : '/api/live/ollama-check', f)
/** What Start says when it joined a session already running: that session's settings apply, not the form's. */
export function joinedNote(gpu?: boolean | null): string {
  const device = gpu === true ? 'on the GPU' : gpu === false ? 'on the CPU' : ''
  return `This stream was already being captioned, so you joined that session${device ? ` (Whisper runs ${device})` : ''}. The form's settings were not used.`
}
export const startLive = (body: LiveSessionStart, f?: Fetch) =>
  postJson<LiveSessionStarted>('/api/live/sessions', body, f)
/** `everyone`: an admin or the PC owner also lists other accounts' sessions. */
export const listLive = (everyone = false, f?: Fetch) =>
  getJson<LiveSessionSummary[]>(everyone ? '/api/live/sessions?everyone=true' : '/api/live/sessions', f)
export const getLive = async (id: string, after: number, f?: Fetch) =>
  getJson<LiveSessionStatus>(`${sessionPath(id)}?after=${Math.max(0, Math.floor(after))}`, f)
export const getLiveChat = async (id: string, after: number, f?: Fetch) =>
  getJson<LiveChatPage>(`${sessionPath(id)}/chat?after=${Math.max(0, Math.floor(after))}`, f)
export const stopLive = async (id: string, f?: Fetch) => postJson<LiveSessionStopped>(`${sessionPath(id)}/stop`, undefined, f)

/** Moves a running session's time limit 60 minutes later; the session's starter only. */
export const extendLive = async (id: string, f?: Fetch) =>
  postJson<LiveSessionExtended>(`${sessionPath(id)}/extend`, undefined, f)

/** Under this many seconds left, the stop bar offers more time. */
export const EXTEND_OFFER_SECONDS = 600

/** The "Add 60 min" label with the time left, or null when it is not offered. */
export function extendLabel(s: Partial<Pick<LiveSessionStatus, 'status' | 'time_left_seconds' | 'can_extend'>>): string | null {
  const left = s.time_left_seconds
  if (s.status !== 'running' || !s.can_extend || left == null || left >= EXTEND_OFFER_SECONDS) return null
  return `Add 60 min (${Math.max(1, Math.ceil(left / 60))} min left)`
}

/** Later lines of the session translate `source` as `english`; the session's starter only. */
export const fixLiveName = async (id: string, body: LiveNameFixAdd, f?: Fetch) =>
  postJson<LiveNameFixes>(`${sessionPath(id)}/names`, body, f)

/** Why Start can't be pressed with this link yet, or null. */
export function checkLiveUrl(url: string, maxLen = MAX_URL_LEN): string | null {
  const u = url.trim()
  if (!u) return 'Still needed: a stream link.'
  if (u.length > maxLen) return 'That link is too long.'
  let parsed: URL
  try {
    parsed = new URL(u)
  } catch {
    return 'Paste a full link starting with https://.'
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return 'Only http:// and https:// links work.'
  return null
}

const clamp = (v: number, [lo, hi]: readonly number[], fallback: number) =>
  Number.isFinite(v) ? Math.min(hi, Math.max(lo, v)) : fallback

/** The engine to show: the remembered one if it can run, else Ollama, else the first that can. */
export function pickEngine(usable: Pick<TranslateEngine, 'name'>[], saved: string, defaultEngine = LIVE_DEFAULT_ENGINE): string {
  if (usable.some((e) => e.name === saved)) return saved
  return (usable.find((e) => e.name === defaultEngine) ?? usable[0])?.name ?? ''
}

/** The one Ollama model Live offers: it runs on Ollama's servers, so Whisper keeps the PC's graphics memory to itself. */
export const LIVE_CLOUD_MODEL = 'gemma4:31b-cloud'

/** Live's view of an engine: Ollama shows only the hosted 31B when it is offered (every account may use it), otherwise the engine as it is. */
export function liveEngineView<T extends Pick<TranslateEngine, 'name' | 'models'> & { cloud_models?: string[] }>(
  engine: T | undefined,
): T | undefined {
  if (!engine || engine.name !== 'ollama' || !engine.cloud_models?.includes(LIVE_CLOUD_MODEL)) return engine
  return { ...engine, models: [LIVE_CLOUD_MODEL] }
}

/** The engine as Live shows it, the model it runs, and the default to label: the hosted 31B is the default when it is the only choice. */
export function resolveLiveModel<T extends Pick<TranslateEngine, 'name' | 'models'> & { cloud_models?: string[] }>(
  engine: T | undefined, saved: string, opts: LiveFormOptions,
) {
  const entry = liveEngineView(engine)
  const onlyCloud = entry?.name === 'ollama' && entry.models?.length === 1 && entry.models[0] === LIVE_CLOUD_MODEL
  const defaults = onlyCloud ? { ...opts, default_model: LIVE_CLOUD_MODEL } : opts
  return { entry, onlyCloud, defaultModel: defaults.default_model, ...resolveModel(entry, saved, defaults) }
}

/** The remembered model if the engine still offers it, else '' (its default);
 *  `fellBack` is true when a remembered choice had to be dropped. */
export function resolveModel(
  engine: Pick<TranslateEngine, 'name' | 'models'> | undefined, saved: string, opts: LiveFormOptions = LIVE_FORM_FALLBACK,
): { model: string; fellBack: boolean } {
  // Ollama's form default is a named model, so '' and a dropped choice both land on it.
  const named = opts.default_model
  const fallback = named && engine?.name === opts.default_engine && engine.models?.includes(named) ? named : ''
  if (!saved) return { model: fallback, fellBack: false }
  const ok = !!engine?.models?.includes(saved)
  return { model: ok ? saved : fallback, fellBack: !ok }
}

// The schema types the height as the server's four literals; the form holds a plain number that is checked
// against the options the server sent, so the narrowing is a cast.
const pickPlayerHeight = (height: number, opts: LiveFormOptions) =>
  (opts.player_heights.includes(height) ? height : opts.defaults.player_height) as LiveSessionStart['player_height']

/** The POST body: numbers clamped as the service would, overlap at most half the chunk. */
export function buildStartBody(form: LiveForm, opts: LiveFormOptions = LIVE_FORM_FALLBACK): LiveSessionStart {
  const d = opts.defaults
  const segment = Math.round(clamp(form.segment_seconds, opts.segment_range, d.segment_seconds))
  const overlap = Math.min(clamp(form.overlap_seconds, opts.overlap_range, d.overlap_seconds), segment / 2)
  return {
    url: form.url.trim(),
    source_language: form.source_language === AUTO_LANGUAGE || opts.languages.some((l) => l.code === form.source_language)
      ? form.source_language : d.source_language,
    ...(form.source_language === AUTO_LANGUAGE && form.auto_languages?.length >= 2
      ? { auto_languages: autoLanguageCodes(opts, form.auto_languages) } : {}),
    whisper_size: opts.whisper_sizes.includes(form.whisper_size) ? form.whisper_size : d.whisper_size,
    segment_seconds: segment,
    overlap_seconds: overlap,
    engine: form.engine || null,
    model: form.model || null,
    max_minutes: form.max_minutes == null || !Number.isFinite(form.max_minutes) ? null
      : clamp(form.max_minutes, opts.max_minutes_range, d.max_minutes),
    spend_limit_usd: clamp(form.spend_limit_usd, opts.spend_limit_range, d.spend_limit_usd),
    use_gpu: form.use_gpu === true,
    reply_without_thinking: form.reply_without_thinking !== false,
    ...(form.read_chat === true ? { read_chat: true } : {}),
    ...(form.delayed_player === true
      ? { delayed_player: true, player_height: pickPlayerHeight(form.player_height, opts) } : {}),
    ...(isId(form.series_id) ? { series_id: form.series_id }
      : isId(form.glossary_drama_id) ? { glossary_drama_id: form.glossary_drama_id } : {}),
  }
}

const isId = (v: number | null): v is number => Number.isInteger(v) && (v as number) > 0

interface GlossaryOption {
  /** 's:<series id>' or 't:<title id>'. */
  value: string
  label: string
  group: string
}

/** The glossary picker, series first and then each title under its series. A
 *  series gives its glossary and the packs of its newest title with a pack choice;
 *  a title gives its series' glossary and its own packs. */
export function glossaryChoices(
  series: { id: number; name: string }[],
  titles: { id: number; name: string; series_id: number | null }[],
): GlossaryOption[] {
  const byId = new Map(series.map((s) => [s.id, s.name]))
  const out: GlossaryOption[] = series.map((s) => ({ value: `s:${s.id}`, label: `Series: ${s.name}`, group: 'Series' }))
  for (const s of series) {
    for (const t of titles.filter((x) => x.series_id === s.id)) {
      out.push({ value: `t:${t.id}`, label: `${t.name} (in ${s.name})`, group: `Titles in ${s.name}` })
    }
  }
  // A title whose series is not in the list still has one, and the server uses its glossary.
  for (const t of titles.filter((x) => x.series_id !== null && !byId.has(x.series_id))) {
    out.push({ value: `t:${t.id}`, label: `${t.name} (in a series)`, group: 'Titles in other series' })
  }
  for (const t of titles.filter((x) => x.series_id === null)) {
    out.push({ value: `t:${t.id}`, label: `${t.name} (No series: only this title's packs)`, group: 'Titles with no series' })
  }
  return out
}

/** The picker value for the remembered choice; '' (None) when it is gone from the list. */
export function glossaryValue(form: Pick<LiveForm, 'glossary_drama_id' | 'series_id'>, options: GlossaryOption[]): string {
  const want = isId(form.series_id) ? `s:${form.series_id}` : isId(form.glossary_drama_id) ? `t:${form.glossary_drama_id}` : ''
  return options.some((o) => o.value === want) ? want : ''
}

/** What the picker value means as the two stored ids. */
export function glossaryIds(value: string): Pick<LiveForm, 'glossary_drama_id' | 'series_id'> {
  const id = Number(value.slice(2))
  if (value.startsWith('s:') && isId(id)) return { glossary_drama_id: null, series_id: id }
  if (value.startsWith('t:') && isId(id)) return { glossary_drama_id: id, series_id: null }
  return { glossary_drama_id: null, series_id: null }
}

export const isActive = isActiveStatus

/** What to put at the top of the page when a session this browser started ends in error: the status line sits under
 *  the whole form, so on a phone a failed start looks like the form coming back with nothing said. */
export function startFailureText(status: { status: string; message?: string | null }, startedHere: boolean): string | null {
  if (!startedHere || status.status !== 'error') return null
  return status.message?.trim() || 'The live session failed.'
}

/** Merge polled cues into the list by id, keeping only the newest `cap`. A cue
 *  that already finished is never put back to pending by a slower, older reply. */
export function mergeCues(prev: LiveCue[], incoming: LiveCue[], cap = CUES_KEPT): LiveCue[] {
  if (!incoming.length) return prev
  const byId = new Map(prev.map((c) => [c.id, c]))
  for (const c of incoming) {
    const have = byId.get(c.id)
    if (!have || have.translation === 'pending' || c.translation !== 'pending') byId.set(c.id, c)
  }
  const all = [...byId.values()].sort((a, b) => a.id - b.id)
  return all.length > cap ? all.slice(all.length - cap) : all
}

/** Where to read from next: the oldest cue still waiting for its translation, else the end. */
export const readFrom = (cues: LiveCue[], next: number) =>
  Math.min(next, cues.find((c) => c.translation === 'pending')?.id ?? next)

export const hasPending = (cues: LiveCue[]) => cues.some((c) => c.translation === 'pending')

/** The newest `n` cues, newest first (the feed order). */
export const feedCues = (cues: LiveCue[], n = FEED_SHOWN) => cues.slice(-n).reverse()

/** "1:05" or "1:02:05" from seconds since the session started. */
export function fmtTs(sec: number): string {
  const s = Math.max(0, Math.floor(Number.isFinite(sec) ? sec : 0))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const ss = String(s % 60).padStart(2, '0')
  return h ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`
}

/** Local clock time (HH:MM) a chat message was sent, from its epoch seconds; empty when the message carried none. */
export function fmtSentAt(sec: number): string {
  if (!Number.isFinite(sec) || sec <= 0) return ''
  return new Date(sec * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

/** The session to show on load: an active one, else the most recent (list is oldest first). */
export function pickSession(list: LiveSessionSummary[]): string | null {
  const active = list.find((s) => isActive(s.status))
  return (active ?? list[list.length - 1])?.session_id ?? null
}

/** The header's LIVE pill: a session this viewer started that is capturing now. Not a queued one, nor one
 *  they joined or (as an admin) can merely see. */
export function ownRunningLive(list: LiveSessionSummary[]): LiveSessionSummary | null {
  return list.find((s) => s.started_by_me && s.status === 'running') ?? null
}

/** The viewer's running Live jobs (a Live job's id is its session's). */
export const ownLiveJobIds = (jobs: readonly JobRecord[]) => jobs.filter((j) => j.page === 'live' && j.status === 'running' && j.owned_by_me).map((j) => j.job_id)

/** The session the LIVE pill names: the viewer's own running session, while the jobs list still has it running as one of
 *  the viewer's Live jobs (the Live list it came from is read only when that set changes). */
export function livePillSession(jobs: readonly JobRecord[], own: LiveSessionSummary | null): LiveSessionSummary | null {
  return own && ownLiveJobIds(jobs).includes(own.session_id) ? own : null
}

/** One status line for the session. */
export function statusLine(
  s: Pick<LiveSessionStatus, 'status' | 'message'> & Partial<Pick<LiveSessionStatus, 'stop_reason' | 'model'>>,
  lines: number,
): string {
  const n = `${lines} line${lines === 1 ? '' : 's'}${s.model ? ` · ${s.model}` : ''}`
  switch (s.status) {
    case 'queued':
      return s.message || 'Waiting for the GPU…'
    case 'running':
      return `${s.message || 'Capturing…'} · ${n}`
    case 'done':
      return `Finished · ${n}`
    case 'cancelled':
      return s.stop_reason ? `${s.stop_reason} · ${n}` : `Stopped · ${n}`
    default:
      return `Stopped with an error: ${s.message || 'the live session failed.'}`
  }
}

/** How the status line reads: an error, a warning (the session stopped itself, or the stream broke off and is being reconnected), or plain. */
export function statusTone(s: Partial<Pick<LiveSessionStatus, 'status' | 'stop_reason' | 'reconnect_attempt'>>): 'error' | 'warn' | 'muted' {
  if (s.status === 'error') return 'error'
  return s.stop_reason || (s.status === 'running' && (s.reconnect_attempt ?? 0) > 0) ? 'warn' : 'muted'
}

/** The caption lag, the lines left untranslated and the chunk joins that fell back to the time rule, or null before a chunk is measured. */
export function lagLine(s: Partial<Pick<LiveSessionStatus, 'lag_seconds' | 'translations_skipped' | 'chunks_measured' | 'overlap_matched' | 'overlap_fallback'>>): string | null {
  if (!s.chunks_measured) return null
  let line = `Captions about ${Math.round(s.lag_seconds ?? 0)} s behind the stream.`
  const skipped = s.translations_skipped ?? 0
  if (skipped) line += ` ${skipped} line${skipped === 1 ? '' : 's'} shown untranslated to keep up.`
  const fallback = s.overlap_fallback ?? 0
  if (fallback) line += ` ${fallback} of ${fallback + (s.overlap_matched ?? 0)} chunk joins used the rougher rule.`
  return line
}

/** What the session's translations have cost: "$0.32 so far" while it runs, "$0.32 spent" after; null on a free engine. */
export function spendLine(s: Partial<Pick<LiveSessionStatus, 'spent_usd' | 'status'>>): string | null {
  if (s.spent_usd == null) return null
  return `$${s.spent_usd.toFixed(2)} ${isActive(s.status) ? 'so far' : 'spent'}`
}

/** One line for the Advanced summary: the values Start would send (a cleared field reads as its default, overlap capped at half the chunk). */
export function advancedSummary(form: LiveForm, opts: LiveFormOptions = LIVE_FORM_FALLBACK): string {
  const f = buildStartBody(form, opts)
  return `Whisper ${f.whisper_size} · chunk ${f.segment_seconds}s · overlap ${f.overlap_seconds}s · ${f.max_minutes === null ? "no time limit" : `stop after ${f.max_minutes} min`} · ${f.use_gpu ? 'GPU' : 'CPU'} · ${f.reply_without_thinking ? 'no thinking' : 'thinking allowed'}`
}

// A 403 on start: from another device this needs a permission the owner grants.
export const LIVE_FORBIDDEN =
  "This account can't start live capture. It needs the “import from a link” permission, and a paid engine also needs “paid engines”. Ask the PC owner, or pick Ollama."
// The server's text for a missing permission. Any other 403 names its own reason (the delayed
// player is PC-only, a cloud model needs a key), which this account's permissions won't fix.
const MISSING_PERMISSION = 'Not allowed.'

/** Plain text for a failed start or stop. */
export function describeLiveError(err: unknown): string {
  const e = err as Partial<ApiError> | null
  if (e?.status === 403 && e.code === 'forbidden' && e.message && e.message !== MISSING_PERMISSION) return e.message
  if (e?.status === 403 && e.code !== MODEL_NOT_DOWNLOADED) return LIVE_FORBIDDEN
  if (e?.status === 409) return 'A live session is already running. Stop it first.'
  const { title, detail } = describeError(err, { serverText: true })
  return detail ? `${title} ${detail}` : title
}

/** Most chat messages kept on the page; the server keeps about as many. */
export const CHAT_KEPT = 300

/** `fresh` merged into `kept` by id (a pending message changes in place), the newest CHAT_KEPT, oldest first. */
export function mergeChat(kept: LiveChatMessage[], fresh: LiveChatMessage[]): LiveChatMessage[] {
  if (!fresh.length) return kept
  const byId = new Map(kept.map((m) => [m.id, m]))
  for (const m of fresh) byId.set(m.id, m)
  return [...byId.values()].sort((a, b) => a.id - b.id).slice(-CHAT_KEPT)
}

/** Where to read the next chat page from: before the oldest message still waiting, so it fills in. */
export function chatReadFrom(kept: LiveChatMessage[], nextId: number): number {
  const waiting = kept.find((m) => m.state === 'pending')
  return waiting ? waiting.id - 1 : nextId
}
