// Pure logic and copy for the Sources page.
// No React here, so everything is unit-tested in sourcesFormat.test.ts.
import { failedWithLogHint, safeDetail } from '../../components/errorMessages'
import { humanizeValue, type BadgeTone } from '../../components/labels'
import { capFirst, pluralLocale } from '../../labels'
import { checkUrl } from './urlImportFormat'
import type {
  SourceDetail,
  SourceErrorView,
  SourceFailedChapter,
  SourceHealth,
  SourcePace,
  SourceStageHealth,
  SourceSummary,
  SourceTier,
  SourceTierResult,
  TierTestResult,
} from '../../types/sources'

export const RESULTS_PAGE = 30
export const CHAPTERS_PAGE = 100

// ---------------------------------------------------------------- search

/** Identifies the "Open on …" button that opened a series (focus returns to it). */
export const openerKey = (source: string, seriesId: string) => `${source}:${seriesId}`

export function looksLikeUrl(text: string): boolean {
  const t = text.trim().toLowerCase()
  return t.includes('://') || t.startsWith('www.')
}

export interface SearchAction {
  link: boolean
  label: 'Search' | 'Open link'
  /** Why the button can't be pressed for this text, or null. */
  reason: string | null
}

/** What Browse's one box does with its text: a title is searched, a link is opened (with the right to import). */
export function searchAction(query: string, canLink: boolean): SearchAction {
  if (!query.trim()) return { link: false, label: 'Search', reason: `Still needed: a title${canLink ? ' or a link' : ''}.` }
  if (!looksLikeUrl(query)) return { link: false, label: 'Search', reason: null }
  if (!canLink) {
    return { link: false, label: 'Search', reason: 'Importing from a link needs the Sources import right. Ask the admin to turn it on for you.' }
  }
  return { link: true, label: 'Open link', reason: checkUrl(query) }
}

/** Enabled sources that can search, in list order; browser-only ones wait while the browser is missing. */
export function searchableSources(sources: SourceSummary[], browserMissing = false): SourceSummary[] {
  return sources.filter((s) => s.enabled && s.supports.search && !(browserMissing && s.needs_browser))
}

const LANGUAGE_ORDER = ['zh', 'ja', 'ko', 'en']
const LANGUAGE_LABELS: Record<string, string> = { zh: 'Chinese', ja: 'Japanese', ko: 'Korean', en: 'English' }
const KIND_ORDER = ['comics', 'novels', 'media'] as const
const KIND_LABELS = { comics: 'Comics', novels: 'Novels', media: 'Audio and video' }
const COMIC_TYPES = ['manga', 'manhua', 'manhwa']

export type SourceLanguageGroup = { language: string; label: string; sources: SourceSummary[] }
export type SourceKindGroup = { kind: string; label: string; languages: SourceLanguageGroup[] }

export function kindOf(s: SourceSummary): (typeof KIND_ORDER)[number] {
  const type = s.content_types[0]
  if (COMIC_TYPES.includes(type)) return 'comics'
  return type === 'novel' ? 'novels' : 'media'
}

// A language outside the known order sorts last, by code.
const languageRank = (code: string) => {
  const i = LANGUAGE_ORDER.indexOf(code)
  return i < 0 ? LANGUAGE_ORDER.length : i
}

/** Kind first (comics, novels, audio and video), then language, then the list order. */
export function sortSourcesByKindAndLanguage<T extends SourceSummary>(sources: T[]): T[] {
  const rank = (s: SourceSummary) => KIND_ORDER.indexOf(kindOf(s))
  return [...sources].sort(
    (a, b) =>
      rank(a) - rank(b) ||
      languageRank(a.languages[0] ?? '') - languageRank(b.languages[0] ?? '') ||
      (a.languages[0] ?? '').localeCompare(b.languages[0] ?? ''),
  )
}

/**
 * Sources grouped by kind, then by language, from each source's own metadata so
 * a new adapter lands in the right place with no list to update. A source takes
 * its first listed language and type. Order inside a group stays the list order.
 */
export function groupSourcesByKindAndLanguage(sources: SourceSummary[]): SourceKindGroup[] {
  const sorted = sortSourcesByKindAndLanguage(sources)
  return KIND_ORDER.map((kind) => {
    const ofKind = sorted.filter((s) => kindOf(s) === kind)
    const codes = [...new Set(ofKind.map((s) => s.languages[0] ?? ''))]
    return {
      kind,
      label: KIND_LABELS[kind],
      languages: codes.map((code) => ({
        language: code,
        label: LANGUAGE_LABELS[code] ?? code.toUpperCase(),
        sources: ofKind.filter((s) => (s.languages[0] ?? '') === code),
      })),
    }
  }).filter((g) => g.languages.length > 0)
}

/** Enabled searchable sources held back until the browser is available. */
export function browserHeldSources(sources: SourceSummary[], browserMissing: boolean): SourceSummary[] {
  return browserMissing ? sources.filter((s) => s.enabled && s.supports.search && s.needs_browser) : []
}

/**
 * The checked sources: every searchable one except those the viewer unticked.
 * The remembered list holds unticked names, so a newly enabled source starts
 * ticked and a name that is no longer enabled simply drops out.
 */
export function selectedSources(searchable: string[], excluded: string[]): string[] {
  return searchable.filter((n) => !excluded.includes(n))
}

/** The unticked names after "All" (none excluded) or "None" (every searchable source excluded). */
export function excludedAfterBulkPick(searchable: string[], pick: 'all' | 'none'): string[] {
  return pick === 'all' ? [] : [...searchable]
}

/** The `sources` field to send: left out when every searchable source is ticked. */
export function searchSourcesParam(searchable: string[], selected: string[]): string[] | undefined {
  return selected.length === searchable.length ? undefined : selected
}

export function searchInSummary(selected: number, total: number, library = false): string {
  // The Library is searched alongside the sites, so with no site ticked nothing is searched at all.
  const withLibrary = library && selected > 0
  const noun = `searchable source${total === 1 ? '' : 's'}`
  const sites = selected === total ? `${withLibrary ? 'all' : 'All'} ${total} ${noun}` : `${selected} of ${total} ${noun}`
  return withLibrary ? `Your Library and ${sites}` : sites
}

/** Why a title can't be searched, or null when it can. */
export function searchDisabledReason(searchable: number, selected: number, remote: boolean): string | null {
  if (searchable === 0) {
    return `Still needed: a source that can search. Turn one on in Sites${remote ? ' on the main PC' : ''}.`
  }
  if (selected === 0) return 'Still needed: at least one source.'
  return null
}

export function resultsHeader(query: string, problems: number): string {
  const r = `Results for "${query}"`
  if (!problems) return r
  return `${r} · ${problems} source${problems === 1 ? '' : 's'} had problems`
}

/** A site result's second line: "Alpha Comics · Chinese". */
export function siteResultMeta(display: string, source: SourceSummary | undefined): string {
  const langs = (source?.languages ?? []).map((l) => LANGUAGE_LABELS[l] ?? l.toUpperCase())
  return langs.length ? `${display} · ${langs.join(' / ')}` : display
}

/**
 * One phrase on how the site is doing now, from the health the app already keeps for it: the site's own light,
 * then the parts its details list as Failing (the same record, so the two never disagree).
 */
export function siteStatus(source: SourceSummary | undefined): { text: string; tone: 'ok' | 'warn' | 'bad' | 'info' } | null {
  if (!source) return null
  if (source.health === 'red') return { text: 'paused after failures', tone: 'bad' }
  if (source.failing_stages.length) return { text: `${source.failing_stages.map((s) => STAGE_LABELS[s].toLowerCase()).join(', ')} failing`, tone: 'bad' }
  if (source.extension_only) return { text: 'works through the extension', tone: 'info' }
  if (source.health === 'yellow' || source.slowed_down) return { text: 'slow right now', tone: 'warn' }
  return { text: 'works well', tone: 'ok' }
}

/** A Library match's second line: its type and how far the household has read. */
export function libraryMatchMeta(mediaType: string, readPercent: number | undefined): string {
  const pct = Math.round(readPercent ?? 0)
  const read = pct >= 100 ? 'finished' : pct > 0 ? `${pct}% read` : 'not started'
  return mediaType ? `${mediaType} · ${read}` : read
}

export function sourceProgressPercent(progress: number | null | undefined): string {
  return progress === null || progress === undefined ? '' : ` ${Math.round(progress * 100)}%`
}

// ---------------------------------------------------------------- errors

export interface SourceErrorCopy {
  text: string
  // A browser check: the page to open yourself (scheme+host+path).
  openUrl?: string
  // Worth offering Try again (a browser check the user may have cleared).
  retry?: boolean
}

type ErrLike = Partial<SourceErrorView> & { details?: unknown }

function detailsOf(err: ErrLike): Record<string, unknown> {
  const d = err.details
  return d && typeof d === 'object' ? (d as Record<string, unknown>) : {}
}

/** Plain-English copy for a failed source call (an ApiError or a search's per-source error). */
export function describeSourceError(err: unknown, source: string, remote = false): SourceErrorCopy {
  const e = (err ?? {}) as ErrLike
  const d = detailsOf(e)
  const reason = d.reason
  if (reason === 'CONTENT_HIDDEN') {
    return { text: `${source} hides some works. Turn on Adult works in Sites${remote ? ' on the main PC' : ''}.` }
  }
  if (reason === 'TOS_PROHIBITED') return { text: `${source}'s terms restrict automated access.` }
  if (reason === 'NOT_SUPPORTED') return { text: `${source} can't do that.` }
  if (reason === 'CANCELLED') return { text: 'Stopped.' }
  if (e.status === 409 && d.handoff) {
    const url = typeof d.open_url === 'string' && /^https?:\/\//i.test(d.open_url) ? d.open_url : undefined
    return { text: `${source} showed a browser check. Baihe never gets past these.`, openUrl: url, retry: true }
  }
  if (e.status === 503) {
    const after = typeof d.retry_after === 'number' ? d.retry_after : 0
    if (after > 0) {
      return {
        text: `${source} is paused after repeated failures. Try again in ${Math.ceil(after / 60)} min.`,
      }
    }
    // The server names the cause (the site changed, a browser is missing,
    // too slow); only a bare outage reads as unreachable.
    const told = reason && reason !== 'SERVER_ERROR' && typeof e.message === 'string' ? safeDetail(e.message) : null
    return { text: told ?? `${source} isn't reachable right now.` }
  }
  const detail = typeof e.message === 'string' ? safeDetail(e.message) : null
  return { text: detail ?? failedWithLogHint(`${source} failed.`) }
}

// ---------------------------------------------------------------- header

/** Page-head meta: "3 sources on · 2 searchable"; paused (red) is shown apart, as a warn badge. */
export function pageSummary(sources: SourceSummary[]): { on: string; paused: number } {
  const on = sources.filter((s) => s.enabled).length
  const searchable = searchableSources(sources).length
  const paused = sources.filter((s) => s.health === 'red').length
  return { on: `${on} source${on === 1 ? '' : 's'} on · ${searchable} searchable`, paused }
}

export function healthTone(light: string): 'ok' | 'warn' | 'bad' {
  return light === 'green' ? 'ok' : light === 'yellow' ? 'warn' : 'bad'
}

export function healthText(light: string): string {
  if (light === 'green') return 'Working'
  if (light === 'yellow') return 'Slow'
  if (light === 'red') return 'Paused'
  return humanizeValue(light)
}

// ---------------------------------------------------------------- series

// ---------------------------------------------------------------- time

/** "just now", "5 min ago", "2 h ago", "3 d ago" for a unix time in seconds. */
export function ago(ts: number | null | undefined, nowMs = Date.now()): string {
  if (!ts) return 'never'
  const s = Math.max(0, nowMs / 1000 - ts)
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`
  return `${Math.floor(s / 86400)} d ago`
}

/** "soon" (also once overdue), "in 5 min", "in 2 h", "in 3 d" for a unix time in seconds. */
export function until(ts: number, nowMs = Date.now()): string {
  const s = ts - nowMs / 1000
  if (s < 60) return 'soon'
  if (s < 3600) return `in ${Math.ceil(s / 60)} min`
  if (s < 86400) return `in ${Math.round(s / 3600)} h`
  return `in ${Math.round(s / 86400)} d`
}

export function isoTime(ts: number | null | undefined): string | undefined {
  return ts ? new Date(ts * 1000).toISOString() : undefined
}

// ---------------------------------------------------------------- detail

const TIER_LABELS: Record<string, string> = {
  STATIC_HTTP: 'Static',
  RENDERED_BROWSER: 'Browser',
  AUTHENTICATED_BROWSER: 'Signed-in',
  USER_ASSISTED_BROWSER: 'You in a browser',
  OFFICIAL_API: 'Official API',
}

/** "2026-10-08" for a unix time in seconds. */
export function isoDay(ts: number): string {
  return new Date(ts * 1000).toISOString().slice(0, 10)
}

type ExtensionMark = Pick<SourceDetail, 'extension_only' | 'extension_marked_at' | 'extension_works_without'>

/** Marked, and no Static or Browser test has passed since: the extension is the way in. */
function extensionOnlyNow(d: ExtensionMark): boolean {
  return !!d.extension_only && !d.extension_works_without
}

export const EXTENSION_ONLY_HINT = 'This now works without the extension: clear the marker?'

export function sourceStatusLabel(d: SourceDetail): string {
  return extensionOnlyNow(d) ? 'Extension only' : humanizeValue(d.status)
}

export function accessMethodLabel(d: SourceDetail): string {
  return extensionOnlyNow(d) ? 'Browser extension' : humanizeValue(d.access_method)
}

/** One line per tier. The marker only replaces the "You in a browser" line, and only while it is untested. */
export function tierLines(tiers: Record<string, SourceTierResult>, mark?: ExtensionMark): string[] {
  return Object.entries(tiers).map(([key, t]) => {
    const label = TIER_LABELS[key] ?? humanizeValue(key)
    if (key === 'USER_ASSISTED_BROWSER' && mark?.extension_only && !t.tested) {
      return `${label}: works (marked by you${mark.extension_marked_at ? `, ${isoDay(mark.extension_marked_at)}` : ''})`
    }
    if (!t.tested) return `${label}: untested`
    if (t.ok) return `${label}: works`
    const why = t.reason ? humanizeValue(t.reason).toLowerCase() : ''
    return `${label}: failed${why ? ` (${why})` : ''}`
  })
}

const ERROR_CATEGORY_LABELS: Record<string, string> = {
  blocked: 'blocked',
  site_down: 'site down',
  page_missing: 'page missing',
  layout_changed: 'layout changed',
  slow: 'slow',
  needs_sign_in: 'needs sign-in',
  domains_unreachable: 'every known address is unreachable',
  other: 'failed',
}

/** Plain words for what went wrong with one part of a site or one chapter; null for nothing, or a kind that
 * says nothing ("other"). */
export function failureKind(category: string | null | undefined): string | null {
  if (category === 'site_down') return 'site error' // The rest of the site can be up.
  return category && category !== 'other' ? ERROR_CATEGORY_LABELS[category] ?? null : null
}

/** Why a chapter keeps failing and how often it was tried: "site error · tried 3 times, last 2 h ago". */
export function failingNote(c: SourceFailedChapter, nowMs = Date.now()): string {
  // An import's text starts with the error's code, and a request's own line has the address in it.
  const text = c.error.replace(/^[A-Z][A-Z_]+: /, '').replace(/\.$/, '')
  const told = text.includes('://') ? null : safeDetail(text)
  // A paid chapter and a sign-in are one kind to the server.
  const kind = c.error_category === 'needs_sign_in' ? 'needs a sign-in or a purchase' : failureKind(c.error_category)
  const last = c.last_attempt ? `, last ${ago(c.last_attempt, nowMs)}` : ''
  return `${kind ?? told ?? 'failed'} · tried ${pluralLocale(c.attempts, 'time')}${last}`
}

/** Plain-language reason for the last failure; the raw error type when the server sent no category. */
export function errorCategoryLabel(h: SourceHealth): string | null {
  if (h.last_error_category) return ERROR_CATEGORY_LABELS[h.last_error_category] ?? 'failed'
  return h.last_error_type || null
}

/** Hover text for the health line: the raw error type, kept for support. */
export function healthTooltip(h: SourceHealth): string | undefined {
  return h.last_error_type ? `Error type: ${h.last_error_type}` : undefined
}

export function healthLine(h: SourceHealth, nowMs = Date.now()): string {
  const parts: string[] = []
  if (h.last_success) parts.push(`Last success ${ago(h.last_success, nowMs)}`)
  if (h.last_failure) {
    parts.push(`last failure ${ago(h.last_failure, nowMs)}${errorCategoryLabel(h) ? ` (${errorCategoryLabel(h)})` : ''}`)
  }
  if (h.last_latency !== null && h.last_latency !== undefined) parts.push(`${h.last_latency.toFixed(1)} s`)
  if (!parts.length) return 'No requests yet.'
  const line = parts.join(' · ')
  return line.charAt(0).toUpperCase() + line.slice(1)
}

const STAGE_LABELS: Record<SourceStageHealth['stage'], string> = {
  search: 'Search',
  series: 'Series page',
  chapters: 'Chapter list',
  pages: 'Chapter pages',
}

export const stageLabel = (s: SourceStageHealth): string => STAGE_LABELS[s.stage] ?? humanizeValue(s.stage)

export function stageState(light: SourceStageHealth['light']): { text: string; tone: BadgeTone } {
  if (light === 'green') return { text: 'Working', tone: 'ok' }
  if (light === 'yellow') return { text: 'Last try failed', tone: 'warn' }
  if (light === 'red') return { text: 'Failing', tone: 'bad' }
  return { text: 'Not used yet', tone: 'neutral' }
}

/** "Last worked 2 h ago · last failed 3 d ago (site error)"; empty for a stage nobody has used. */
export function stageLine(s: SourceStageHealth, nowMs = Date.now()): string {
  const parts: string[] = []
  if (s.last_success) parts.push(`last worked ${ago(s.last_success, nowMs)}`)
  if (s.last_failure) {
    const why = failureKind(s.last_error_category)
    parts.push(`last failed ${ago(s.last_failure, nowMs)}${why ? ` (${why})` : ''}`)
  }
  return capFirst(parts.join(' · '))
}

/** Whether "Check now" may ask the site: it is on, answers plain requests, and is not paused. */
export function canCheckStages(d: SourceDetail): boolean {
  return d.enabled && !d.needs_browser && !d.extension_only && !pausedFor(d.health_detail.retry_after)
}

export function pausedFor(retryAfter: number | null | undefined): string | null {
  if (!retryAfter || retryAfter <= 0) return null
  return `Paused for another ${Math.ceil(retryAfter / 60)} min.`
}

// ---------------------------------------------------------------- settings

// The per-tier "Test now" buttons, in ladder order.
export const TIER_TESTS: { tier: SourceTier; key: string }[] = [
  { tier: 'static', key: 'STATIC_HTTP' },
  { tier: 'browser', key: 'RENDERED_BROWSER' },
  { tier: 'signed_in', key: 'AUTHENTICATED_BROWSER' },
]
export const sourceTierLabel = (tier: SourceTier) => TIER_LABELS[TIER_TESTS.find((t) => t.tier === tier)!.key]

export function tierTestLine(r: TierTestResult): string {
  const label = sourceTierLabel(r.tier)
  if (r.ok) return `${label}: works.`
  // The detail already says what to install; "not installed" would read as if the browser were missing.
  if (r.reason === 'NOT_INSTALLED' && r.detail) return `${label}: ${r.detail.replace(/\.$/, '')}.`
  const why = r.reason ? humanizeValue(r.reason).toLowerCase() : 'failed'
  return `${label}: ${why}${r.detail ? ` (${r.detail})` : ''}.`
}

// What the stored pace values are called on screen; the values themselves are unchanged.
export const PACE_LABELS: Record<SourcePace, string> = { careful: 'Gentle', normal: 'Standard', fast: 'Fast' }

// Shown once above the Sites table, not on every unvetted row.
export const FAST_NOTE = "Fast is only available for sites whose rules we've checked."

export const paceOptionLabel = (pace: SourcePace, fastAllowed: boolean): string =>
  pace === 'fast' && !fastAllowed ? `${PACE_LABELS.fast} (not available)` : PACE_LABELS[pace]

/** The one line under a site's Rules selector; the Fast explanation is shown once above the table. */
export function paceHelp(s: Pick<SourceSummary, 'pace' | 'slowed_down'>): string {
  if (s.slowed_down) return 'Slowed down: this site asked us to wait. It eases off by itself.'
  return s.pace === 'careful' ? 'Gentle: slower, with more breaks.' : ''
}
