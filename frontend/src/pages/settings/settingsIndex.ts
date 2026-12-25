// Static registry behind Settings search, the tab bar and each card's starting state. Every card on the
// page belongs to exactly one tab and needs an entry (a test enforces both); notable fields get their own
// entry so "ollama" finds the card that holds them.
import type { DiagnosticsCard } from '../diagnostics/diagnosticsTabs'
import type { LibraryToolsTab } from '../libraryTools/libraryToolsTabs'
import type { AdminCard, Route } from '../../router'
import type { FeatureName } from '../../api/features'

export type SettingsTab = 'translation' | 'costs' | 'transcription' | 'connections' | 'updates' | 'account' | 'advanced'

// Each tab starts with only its first card open until the person folds things their own way, so a tab
// reads as a list of one-line summaries with one card to start from. `in` names the card a card folds inside.
type SettingsCardSpec = { id: string; in?: string }

export const SETTINGS_TABS: { id: SettingsTab; label: string; cards: SettingsCardSpec[] }[] = [
  {
    id: 'translation',
    label: 'Engines and keys',
    cards: [
      { id: 'engine-routing' },
      { id: 'openai-compatible' },
      { id: 'server-addresses' },
      { id: 'defaults' },
      { id: 'language-packs' },
      { id: 'quick-video' },
    ],
  },
  {
    id: 'costs',
    label: 'Costs',
    cards: [
      { id: 'spending' },
      { id: 'spend-history' },
      { id: 'past-costs' },
    ],
  },
  {
    id: 'transcription',
    label: 'Transcription and jobs',
    cards: [
      { id: 'performance' },
      { id: 'transcription-tuning' },
      { id: 'timing-splitting', in: 'transcription-tuning' },
      { id: 'blocked-phrases', in: 'transcription-tuning' },
      { id: 'speaker-detection', in: 'transcription-tuning' },
      { id: 'transcription-experiments', in: 'transcription-tuning' },
    ],
  },
  {
    id: 'connections',
    label: 'Alerts and connections',
    cards: [
      { id: 'notifications' },
      { id: 'pc-alerts' },
      { id: 'jellyfin' },
      { id: 'extension' },
      { id: 'inbox' },
    ],
  },
  {
    id: 'updates',
    label: 'Updates',
    cards: [
      { id: 'updates' },
    ],
  },
  {
    id: 'account',
    label: 'My account and look',
    cards: [
      { id: 'sharing' },
      { id: 'limits' },
      { id: 'display' },
      { id: 'reading' },
      { id: 'phone-app' },
      { id: 'customize-menu' },
      { id: 'devices' },
      { id: 'extension-devices' },
      { id: 'ollama-key' },
    ],
  },
  {
    id: 'advanced',
    label: 'Advanced',
    cards: [
      { id: 'advanced' },
      { id: 'web-search' },
      { id: 'keys-file' },
      { id: 'developer-mode' },
    ],
  },
]

// Cards whose every action is a PC-only call (the settings POSTs are local_only): away from the PC
// the page leaves them out instead of showing a "Run this on the main PC." note.
export const PC_ONLY_CARDS: ReadonlySet<string> = new Set([
  'openai-compatible', 'server-addresses', 'defaults', 'quick-video', 'spending', 'spend-history', 'past-costs',
  'notifications', 'pc-alerts',
  'jellyfin', 'web-search', 'inbox', 'extension',
  'performance', 'advanced', 'keys-file', 'transcription-tuning', 'timing-splitting', 'blocked-phrases', 'speaker-detection', 'transcription-experiments', 'developer-mode',
])

// Cards that disappear with a feature switch (lib/features.py). The extension's
// device-token card stays so a token can still be revoked with the area off.
export const FEATURE_CARDS: Record<string, FeatureName> = { jellyfin: 'jellyfin', extension: 'extension' }

const TAB_OF_CARD = new Map(SETTINGS_TABS.flatMap((t) => t.cards.map((c) => [c.id, t.id] as const)))
const OPEN_BY_DEFAULT = new Set(SETTINGS_TABS.map((t) => t.cards[0].id))

const PARENT_OF = new Map(SETTINGS_TABS.flatMap((t) => t.cards.flatMap((c) => (c.in ? [[c.id, c.in] as const] : []))))

export const tabOfCard = (cardId: string): SettingsTab | undefined => TAB_OF_CARD.get(cardId)
export const partsOfCard = (cardId: string): string[] => [...PARENT_OF].filter(([, parent]) => parent === cardId).map(([id]) => id)

/** The cards to open for `ids`: each one and the card it folds inside, so a hit or link on a part is not left inside a closed card. */
export function withParents(ids: Iterable<string>): Set<string> {
  const out = new Set(ids)
  for (const id of [...out]) {
    const parent = PARENT_OF.get(id)
    if (parent) out.add(parent)
  }
  return out
}

/** The cards a search shows for its hits: withParents, plus every part of a card that matched by its own name. */
export function cardsToShow(ids: Iterable<string>): Set<string> {
  const matched = [...ids]
  const out = withParents(matched)
  for (const id of matched) for (const part of partsOfCard(id)) out.add(part)
  return out
}
export const settingsCardStartsOpen = (cardId: string): boolean => OPEN_BY_DEFAULT.has(cardId)

type SettingsEntry = { cardId: string; label: string; keywords: string }

const e = (cardId: string, label: string, keywords = ''): SettingsEntry => ({ cardId, label, keywords })

export const SETTINGS_INDEX: SettingsEntry[] = [
  e('engine-routing', 'Which engine does what', 'engines keys api key test gemini openai routing'),
  e('openai-compatible', 'OpenAI-compatible server', 'openrouter together lm studio vllm llama.cpp local model base url address endpoint api key custom provider engine'),
  e('server-addresses', 'Server addresses', 'ollama url server address endpoint local model'),
  e('defaults', 'Translation style', 'english variant locale style note default novel chapters parallel at once lanes faster comic glossary honorifics sound effects cultivation ranks quick read scanlate'),
  e('language-packs', 'Language packs', 'honorifics address terms kinship set phrases glossary built-in defaults'),
  e('quick-video', 'One-click translate', 'quick video link profile one button download watch once translation profile default'),

  e('spending', 'Spending', 'monthly cap budget cost counter reset usd person limit'),
  e('past-costs', 'Recalculate past costs', 'cost by title history spend'),
  e('spend-history', 'Spend history', 'monthly spend chart months'),

  e('notifications', 'Notifications', 'alerts channels push discord ntfy webhook'),
  e('notifications', 'Pop-up on this PC when a job finishes', 'notify me completion'),
  e('pc-alerts', 'PC alerts', 'gpu temperature throttling ram cpu disk space gpu memory limit minutes warning hot full'),
  e('updates', 'Updates', 'app updates version upgrade release phone app android apk packages python pip outdated'),
  e('updates', 'Update Baihe', 'upgrade restart git latest version check'),
  e('updates', 'Browser extension update', 'reload out of date older copy'),

  e('sharing', 'Sharing', 'share new items household library'),
  e('display', 'Display', 'page width layout wide full text size font zoom bigger smaller density compact comfortable spacing tight style soft frost'),
  e('reading', 'Reading', 'reader novel comic theme font text size spacing width lines per page pronunciation spoiler both english original tap zones background page number keep screen on low data library updates check tracked series followed titles auto import save folder cbz sites'),
  e('phone-app', 'Phone app', 'android alerts notifications notify phone tap open finished live channel clipboard link offer'),
  e('customize-menu', 'Menu items', 'customize menu navigation hide pages order'),
  e('devices', 'Signed-in devices', 'sessions sign out'),
  e('extension-devices', 'Extension and Grab devices', 'browser extension devices token pair extension tokens grab phone'),
  e('ollama-key', 'Your Ollama key', 'ollama cloud api key account quota own'),
  e('limits', 'Your limits', 'daily jobs spending monthly cap titles quota limit used left'),

  e('jellyfin', 'Jellyfin', 'media server missing subtitles'),
  e('web-search', 'Web search', 'search lookup'),
  e('inbox', 'Watch folder', 'inbox drop files folder import automatically audio video'),
  e('extension', 'Browser extension', 'bridge capture'),

  e('performance', 'Jobs and GPU', 'performance gpu use gpu limit jobs at once parallel ollama graphics'),
  e('performance', 'Resume interrupted batches', 'batch resume bulk auto resume startup translation batches'),
  e('performance', 'Keep free memory', 'vram ram graphics reserve other programs pause hot temperature stop jellyfin'),
  e('advanced', 'Offline, paths and limits', 'advanced ocr offline models downloads uploads'),
  e('advanced', 'Ollama context window', 'num_ctx tokens offline'),
  e('advanced', 'Offline Whisper model folder', 'faster-whisper hugging face'),
  e('advanced', 'OCR backend', 'tesseract paddleocr manga_ocr'),
  e('advanced', 'Downloads', 'cookies browser yt-dlp lncrawl novel downloader'),
  e('advanced', 'Program locations', 'paths cookie file tesseract lncrawl command'),
  e('advanced', 'Upload size limit', 'uploads max mb'),
  e('keys-file', 'Keys file and environment', 'env dotenv keys file environment variables set not set port public address webhook'),
  e('transcription-tuning', 'Transcription tuning', 'how speech becomes lines'),
  e('blocked-phrases', 'Blocked phrases', 'hallucination invented made up subscribe credits remove filter'),
  e('speaker-detection', 'Speaker detection model', 'speaker model nemotron pyannote diarization who is speaking'),
  e('timing-splitting', 'Timing and splitting', 'voice detection vad silence line length split long lines sentence grouping scene break pause threshold seconds characters reset default'),
  e('transcription-experiments', 'Advanced transcription', 'transcription experiments asr whisper experimental qwen batch size mixed languages forced aligner'),
  e('developer-mode', 'Developer Mode', 'assistant benchmark lab maintenance ai developer'),
  e('developer-mode', 'Keep Quick read pages for debugging', 'quick read debug copies pages reproduce'),
]

type SettingsMatch = {
  /** Card ids with at least one matching entry. */
  cardIds: Set<string>
  /** Matching cards per tab. */
  counts: Record<SettingsTab, number>
  total: number
}

/** Entries match when every word of the query is in the label or keywords; an empty query matches nothing here. */
export function filterSettings(query: string, available: ReadonlySet<string>): SettingsMatch {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean)
  const cardIds = new Set<string>()
  const counts = Object.fromEntries(SETTINGS_TABS.map((t) => [t.id, 0])) as Record<SettingsTab, number>
  for (const entry of SETTINGS_INDEX) {
    if (!available.has(entry.cardId) || cardIds.has(entry.cardId)) continue
    const hay = `${entry.label} ${entry.keywords}`.toLowerCase()
    if (words.length && words.every((w) => hay.includes(w))) {
      cardIds.add(entry.cardId)
      counts[tabOfCard(entry.cardId)!] += 1
    }
  }
  return { cardIds, counts, total: cardIds.size }
}

// Setup that lives on Diagnostics, Jobs, Library tools or People and access rather than here. Search lists it as a link, so a
// person who looks for "models" or "backup" in Settings is sent to the page that has it.
type ElsewhereEntry = { label: string; page: 'Diagnostics' | 'Jobs' | 'Library tools' | 'People and access'; to: Route; keywords: string; requires: 'admin.diagnostics' | 'admin.users.read' | 'library.read'; pcOnly: boolean }

const diag = (card: DiagnosticsCard, label: string, keywords: string): ElsewhereEntry =>
  ({ label, page: 'Diagnostics', to: { name: 'diagnostics', card }, keywords, requires: 'admin.diagnostics', pcOnly: true })
const tools = (tab: LibraryToolsTab, label: string, keywords: string, pcOnly = false): ElsewhereEntry =>
  ({ label, page: 'Library tools', to: { name: 'library-tools', tab }, keywords, requires: 'library.read', pcOnly })

const people = (card: AdminCard, label: string, keywords: string, pcOnly = false): ElsewhereEntry =>
  ({ label, page: 'People and access', to: { name: 'admin', card }, keywords, requires: 'admin.users.read', pcOnly })

export const ELSEWHERE_INDEX: ElsewhereEntry[] = [
  diag('recommended', 'Recommended installs', 'install setup first run packages'),
  diag('packages', 'Packages', 'install python package dependency missing'),
  diag('ffmpeg', 'ffmpeg', 'video audio install'),
  diag('cuda-runtime', 'CUDA runtime for GPU Whisper', 'gpu cuda nvidia whisper install'),
  diag('models', 'Models', 'models download whisper ollama local model offline'),
  diag('model-status', 'Cloud models', 'models health working check'),
  diag('loaded-models', 'Loaded models', 'models memory vram gpu unload ollama'),
  diag('process-memory', 'Memory by process', 'memory ram vram gpu'),
  diag('test-models', 'Test my models', 'models test check'),
  diag('ports', 'Ports', 'port address network server'),
  diag('log', 'Log', 'log errors app log'),
  diag('log-copy', 'Weekly log copy', 'logs send logs scrubbed copy weekly folder support problems'),
  { label: 'Quick read cache', page: 'Jobs', to: { name: 'jobs', view: 'quick' }, keywords: 'quick read cache clear pages space disk size old days grab phone temporary', requires: 'library.read', pcOnly: true },
  tools('organize', 'Series and presets', 'series presets organize'),
  tools('voices', 'Voices', 'voices voice bank dubbing tts clone'),
  tools('activity', 'Library costs', 'costs history log jobs cost'),
  tools('backup', 'Backups: schedule, back up now, restore', 'backup restore copy automatic backups schedule frequency copies', true),
  tools('organize', 'Save folder', 'comic manga downloads folder saved chapters cbz', true),
  tools('storage', 'Storage', 'disk space storage size cleanup', true),
  tools('storage', 'Data folder', 'data folder location move library path', true),
  people('people', 'Sign-in accounts', 'people users members accounts household invite password role permissions admin sign in login'),
  people('activity', 'Activity log', 'audit log who did what history'),
  people('remote', 'Set up remote access', 'remote access setup away outside home internet google sign-in domain secret', true),
  people('address', 'Public address check', 'remote access address tunnel cdn url away outside home internet', true),
  people('uploads', 'Uploads from away', 'allow uploads from away remote upload admin 7 days', true),
  people('pc-profiles', 'PC profiles', 'guest owner pin hide private titles brothers lock', true),
]

/** Same word rule as filterSettings; `allowed` drops what this person or device cannot open. */
export function filterElsewhere(query: string, allowed: (entry: ElsewhereEntry) => boolean): ElsewhereEntry[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean)
  if (!words.length) return []
  return ELSEWHERE_INDEX.filter((entry) => {
    const hay = `${entry.label} ${entry.page} ${entry.keywords}`.toLowerCase()
    return allowed(entry) && words.every((w) => hay.includes(w))
  })
}

export const settingsCardKey = (cardId: string) => `settings.card.${cardId}`

export const tabFoldKeys = (tab: SettingsTab): string[] =>
  SETTINGS_TABS.find((t) => t.id === tab)!.cards.map((c) => settingsCardKey(c.id))
