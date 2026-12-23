import { browserStorage, isRecord, readPref, usePersistedState, writePref } from './hooks/usePersistedState'
import { canFetchList, type PhoneSeries } from './phoneList'

/** A series followed on this phone only: kept in this phone's storage, never sent to the server. */
export type TrackedPhoneSeries = {
  url: string
  title: string
  cover: string
  // The site it came from, so it can be opened again without picking the site first.
  site: { name: string; url: string; lang: string; popular_url?: string; latest_url?: string }
  /** How many chapters the series had when it was last looked at; anything above is new. */
  known: number
  /** The chapter last opened. */
  lastRead: string
  /** When this entry last changed, for syncing with the PC. */
  at?: number
}

export const TRACKED_KEY = 'browse.phoneTracked'
/** Series stopped on this phone and when, so a sync can tell "removed" from "never had". */
export const GONE_KEY = 'browse.phoneTrackedGone'
const KEY = TRACKED_KEY
// Matches the cap on read marks: without one the removals grow for as long as the phone is used.
const MAX_GONE = 300

export const isSite = (v: unknown): boolean =>
  isRecord(v) && typeof v.name === 'string' && typeof v.url === 'string' && typeof v.lang === 'string'

const isTrackedEntry = (v: unknown): v is TrackedPhoneSeries =>
  isRecord(v) && typeof v.url === 'string' && typeof v.title === 'string' && typeof v.cover === 'string' && isSite(v.site) &&
  typeof v.known === 'number' && typeof v.lastRead === 'string' && (v.at === undefined || typeof v.at === 'number')

/** A bad entry is left out on its own, so it cannot take the rest of the list with it. */
export const parseTracked = (raw: unknown): TrackedPhoneSeries[] | null => (Array.isArray(raw) ? raw.filter(isTrackedEntry) : null)

export const parseGone = (raw: unknown): Record<string, number> | null =>
  isRecord(raw) ? (Object.fromEntries(Object.entries(raw).filter(([, at]) => typeof at === 'number')) as Record<string, number>) : null

/** Keeps the latest removals. */
export function capGone(gone: Record<string, number>): Record<string, number> {
  const entries = Object.entries(gone)
  if (entries.length <= MAX_GONE) return gone
  return Object.fromEntries(entries.sort((a, b) => b[1] - a[1]).slice(0, MAX_GONE))
}

export function usePhoneTracked(): [TrackedPhoneSeries[], (next: TrackedPhoneSeries[]) => void] {
  return usePersistedState<TrackedPhoneSeries[]>(KEY, [], parseTracked)
}

/** The series' chapter count: the site's own total when it gives one (a long list is paged). */
export const chapterCount = (s: Pick<PhoneSeries, 'total' | 'chapters'>): number => Math.max(s.total, s.chapters.length)

export const isTracked = (list: TrackedPhoneSeries[], url: string): boolean => list.some((t) => t.url === url)

export function track(list: TrackedPhoneSeries[], entry: TrackedPhoneSeries): TrackedPhoneSeries[] {
  return isTracked(list, entry.url) ? list : [...list, { ...entry, at: Date.now() }]
}

export function untrack(list: TrackedPhoneSeries[], url: string): TrackedPhoneSeries[] {
  const storage = browserStorage()
  writePref(storage, GONE_KEY, capGone({ ...readPref(storage, GONE_KEY, {}, parseGone), [url]: Date.now() }))
  return list.filter((t) => t.url !== url)
}

/** Changes one entry; the list is returned as it was when the series is not tracked. */
export function update(list: TrackedPhoneSeries[], url: string, change: Partial<TrackedPhoneSeries>): TrackedPhoneSeries[] {
  return list.map((t) => (t.url === url ? { ...t, ...change, at: Date.now() } : t))
}

/** Chapters the series has beyond those known when it was last looked at. */
export const newChapters = (t: TrackedPhoneSeries, latest: number): number => Math.max(0, latest - t.known)

/** Notes what was just seen of a tracked series, from storage as it is now, so a tap made while it loaded is not undone. */
export function noteSeen(url: string, seen: { known?: number; lastRead?: string; title?: string; cover?: string }): TrackedPhoneSeries[] {
  const storage = browserStorage()
  const list = readPref(storage, KEY, [], parseTracked)
  const change: Partial<TrackedPhoneSeries> = {}
  if (seen.known !== undefined) change.known = seen.known
  if (seen.lastRead !== undefined) change.lastRead = seen.lastRead
  if (seen.title) change.title = seen.title
  if (seen.cover) change.cover = seen.cover
  const next = update(list, url, change)
  writePref(storage, KEY, next)
  return next
}

/** How many series are tracked on this phone; 0 outside the app, where they are not shown. */
export function usePhoneTrackedCount(): number {
  const [tracked] = usePhoneTracked()
  return canFetchList() ? tracked.length : 0
}
