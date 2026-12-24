// Pure Reader helpers: the Aa preferences (kept in localStorage), paging,
// resume and the spoiler boundary. No React here so it is unit-tested.

import type { ThemeLook } from '../../theme'
import type { StorageLike } from '../../components/sectionStorage'
import type { ReaderChatTurn, ReaderOverview, ReaderPageParams } from '../../types/reader'
import type { TranslateEngine } from '../../types/translate'

export type ReaderTheme = 'auto' | 'light' | 'sepia' | 'dark'
// Which side of each line the page shows: the original beside the English (as it has always been), or one of them alone.
export type ReaderShow = 'both' | 'en' | 'raw'
export type ReaderFont = 'system' | 'serif' | 'sans-serif' | 'monospace'

export interface ReaderPrefs {
  theme: ReaderTheme
  font: ReaderFont
  fontSize: number
  lineHeight: number
  maxWidth: number
  chapterSize: number
  spoilerFree: boolean
  readings: boolean
  show: ReaderShow
}

export const PREFS_KEY = 'baihe.reader.prefs'

export const DEFAULT_PREFS: ReaderPrefs = {
  theme: 'auto',
  font: 'system',
  fontSize: 22,
  lineHeight: 2.4,
  maxWidth: 1200,
  chapterSize: 40,
  spoilerFree: true,
  readings: true,
  show: 'both',
}

// Bounds match the API's query validation (api/routers/reader_routes.py).
export const FONT_SIZE = { min: 10, max: 48 }
export const CHAPTER_SIZE = { min: 10, max: 200, step: 10 }

export const THEME_OPTIONS: [ReaderTheme, string][] = [
  ['auto', 'Match app'],
  ['light', 'Light'],
  ['sepia', 'Sepia'],
  ['dark', 'Dark'],
]
export const SHOW_OPTIONS: [ReaderShow, string][] = [
  ['both', 'Both'],
  ['en', 'English'],
  ['raw', 'Original'],
]
export const FONT_OPTIONS: [ReaderFont, string][] = [
  ['system', 'System'],
  ['serif', 'Serif'],
  ['sans-serif', 'Sans serif'],
  ['monospace', 'Monospace'],
]
export const SPACING_OPTIONS: [number, string][] = [
  [1.6, 'Tight'],
  [2.0, 'Normal'],
  [2.4, 'Relaxed'],
  [3.0, 'Loose'],
]
export const WIDTH_OPTIONS: [number, string][] = [
  [700, 'Narrow'],
  [1000, 'Medium'],
  [1200, 'Wide'],
  [2400, 'Full'],
]

const clampInt = (v: unknown, min: number, max: number, fallback: number) =>
  typeof v === 'number' && Number.isFinite(v) ? Math.min(max, Math.max(min, Math.round(v))) : fallback

function pick<T>(v: unknown, options: [T, string][], fallback: T): T {
  return options.some(([o]) => o === v) ? (v as T) : fallback
}

/** Any stored value -> valid prefs; unknown or out-of-range fields fall back to the defaults. */
export function sanitizePrefs(raw: unknown): ReaderPrefs {
  const r = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
  const d = DEFAULT_PREFS
  return {
    theme: pick(r.theme, THEME_OPTIONS, d.theme),
    font: pick(r.font, FONT_OPTIONS, d.font),
    fontSize: clampInt(r.fontSize, FONT_SIZE.min, FONT_SIZE.max, d.fontSize),
    lineHeight: pick(r.lineHeight, SPACING_OPTIONS, d.lineHeight),
    maxWidth: pick(r.maxWidth, WIDTH_OPTIONS, d.maxWidth),
    chapterSize: roundChapterSize(r.chapterSize),
    spoilerFree: typeof r.spoilerFree === 'boolean' ? r.spoilerFree : d.spoilerFree,
    readings: typeof r.readings === 'boolean' ? r.readings : d.readings,
    show: pick(r.show, SHOW_OPTIONS, d.show),
  }
}

/** Lines per page: 10-200 in steps of 10. */
export function roundChapterSize(v: unknown): number {
  if (typeof v !== 'number' || !Number.isFinite(v)) return DEFAULT_PREFS.chapterSize
  const stepped = Math.round(v / CHAPTER_SIZE.step) * CHAPTER_SIZE.step
  return Math.min(CHAPTER_SIZE.max, Math.max(CHAPTER_SIZE.min, stepped))
}

export function loadPrefs(storage: StorageLike | null): ReaderPrefs {
  if (!storage) return { ...DEFAULT_PREFS }
  try {
    const raw = storage.getItem(PREFS_KEY)
    return raw === null ? { ...DEFAULT_PREFS } : sanitizePrefs(JSON.parse(raw))
  } catch {
    return { ...DEFAULT_PREFS }
  }
}

export function savePrefs(storage: StorageLike | null, prefs: ReaderPrefs): boolean {
  if (!storage) return false
  try {
    storage.setItem(PREFS_KEY, JSON.stringify(prefs))
    return true
  } catch {
    return false
  }
}

/** Query for GET /page. Phones leave max_width out so the page fills the iframe. */
export function pageParams(
  prefs: ReaderPrefs,
  page: number,
  opts: { phone: boolean; appLook: ThemeLook },
): ReaderPageParams {
  // The server page has no OLED look; the app's black falls back to its dark page.
  const theme = prefs.theme === 'auto' ? (opts.appLook === 'oled' ? 'dark' : opts.appLook) : prefs.theme
  const p: ReaderPageParams = {
    page,
    chapter_size: prefs.chapterSize,
    theme,
    font_size: prefs.fontSize,
    line_height: prefs.lineHeight,
    font: prefs.font,
    readings: prefs.readings,
  }
  if (!opts.phone) p.max_width = prefs.maxWidth
  return p
}

export const clampPage = (page: number, count: number) => Math.min(Math.max(1, Math.floor(page)), count)

/**
 * Where to resume: the last line read, whose page the server finds (pages follow a
 * novel's chapters and "Lines per page", so a saved page number from another layout
 * would land wrong), else the saved page. The server reports a missing line as 0, so
 * 0 falls back to the saved page.
 */
export function resumeTarget(ov: Pick<ReaderOverview, 'line_count' | 'last_page' | 'last_line_idx'>): { line: number } | { page: number } {
  if (ov.last_line_idx !== null && ov.last_line_idx > 0) return { line: Math.min(ov.last_line_idx, Math.max(0, ov.line_count - 1)) }
  return { page: Math.max(1, Math.floor(ov.last_page || 1)) }
}

/**
 * Spoiler-free boundary: the last line of the current page. The saved
 * progress reports it exactly; until then the page's own last line is used.
 * undefined = no limit (Spoiler-free off).
 */
export function spoilerBoundary(spoilerFree: boolean, knownLastIdx: number | null, pageLastIdx: number): number | undefined {
  if (!spoilerFree) return undefined
  if (knownLastIdx !== null && knownLastIdx >= 0) return knownLastIdx
  return Math.max(0, pageLastIdx)
}

/** "38% · about 2h 10m · 480 lines" */
export function metricsLine(ov: Pick<ReaderOverview, 'percent_complete' | 'length_display' | 'line_count'>): string {
  const pct = `${Math.round(ov.percent_complete)}%`
  const length = !ov.length_display ? '' : /^under\b/.test(ov.length_display) ? ov.length_display : `about ${formatLength(ov.length_display)}`
  return [pct, length, `${ov.line_count} lines`]
    .filter(Boolean)
    .join(' · ')
}

const MAX_CHAT_TURNS = 40
// Server caps (api/schemas/reader.py ReaderChatTurn/ReaderAskRequest): 20,000
// characters per turn, and about 100,000 across the history.
const MAX_TURN_CHARS = 20_000
const MAX_HISTORY_CHARS = 100_000

/**
 * Q&A history as the API accepts it: each turn cut to 20,000 characters,
 * then the oldest turns dropped until at most 40 turns and 100,000
 * characters remain.
 */
export function trimHistory(
  turns: ReaderChatTurn[],
  max = MAX_CHAT_TURNS,
  maxChars = MAX_HISTORY_CHARS,
): ReaderChatTurn[] {
  const out = turns.map((t) => (t.content.length > MAX_TURN_CHARS ? { ...t, content: t.content.slice(0, MAX_TURN_CHARS) } : t))
  let total = out.reduce((n, t) => n + t.content.length, 0)
  let start = Math.max(0, out.length - max)
  for (let i = 0; i < start; i++) total -= out[i].content.length
  while (start < out.length && total > maxChars) total -= out[start++].content.length
  return out.slice(start)
}

/** "3m" -> "3 min", "2h 10m" -> "2 h 10 min"; other text unchanged. */
export function formatLength(display: string): string {
  return display.replace(/(\d+)h\b/g, '$1 h').replace(/(\d+)m\b/g, '$1 min')
}

// The remembered engine while it can still run, else one every account may use, else the first. Ollama comes
// before a free server of the owner's own, so adding a server doesn't switch readers who never picked an engine.
export function readerEngine(engines: TranslateEngine[], remembered: string): string {
  if (engines.some((e) => e.name === remembered)) return remembered
  return (engines.find((e) => e.name === 'ollama') ?? engines.find((e) => e.free) ?? engines[0])?.name ?? ''
}
