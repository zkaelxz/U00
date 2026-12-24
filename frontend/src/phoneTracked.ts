import { useCallback, useState } from 'react'

import { isRecord, readPref } from './hooks/usePersistedState'
import { accountStorage, changeAccountPref } from './hooks/useSession'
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

const loadTracked = (): TrackedPhoneSeries[] => readPref(accountStorage, TRACKED_KEY, [], parseTracked)

/** Changes the stored list as it is now, so a tap made while a page loaded is not undone. */
export const changeTracked = (change: (list: TrackedPhoneSeries[]) => TrackedPhoneSeries[]): TrackedPhoneSeries[] =>
  changeAccountPref(TRACKED_KEY, [], parseTracked, change)

/** The list, a way to change it, and a way to read it again after a sync. */
export function usePhoneTracked() {
  const [tracked, setTracked] = useState(loadTracked)
  const change = useCallback((to: Parameters<typeof changeTracked>[0]) => setTracked(changeTracked(to)), [])
  const reload = useCallback(() => setTracked(loadTracked()), [])
  return { tracked, change, reload }
}

/** The series' chapter count: the site's own total when it gives one (a long list is paged). */
export const chapterCount = (s: Pick<PhoneSeries, 'total' | 'chapters'>): number => Math.max(s.total, s.chapters.length)

export const isTracked = (list: TrackedPhoneSeries[], url: string): boolean => list.some((t) => t.url === url)

export function track(list: TrackedPhoneSeries[], entry: TrackedPhoneSeries, now = Date.now()): TrackedPhoneSeries[] {
  return isTracked(list, entry.url) ? list : [...list, { ...entry, at: now }]
}

export const untrack = (list: TrackedPhoneSeries[], url: string): TrackedPhoneSeries[] => list.filter((t) => t.url !== url)

/** Notes that a series was stopped on this phone; goes with every untrack(). */
export function noteGone(url: string, now = Date.now()): void {
  changeAccountPref<Record<string, number>>(GONE_KEY, {}, parseGone, (gone) => capGone({ ...gone, [url]: now }))
}

/** Changes one entry; the list is returned as it was when the series is not tracked. */
export function update(list: TrackedPhoneSeries[], url: string, change: Partial<TrackedPhoneSeries>, now = Date.now()): TrackedPhoneSeries[] {
  return list.map((t) => (t.url === url ? { ...t, ...change, at: now } : t))
}

/** Chapters the series has beyond those known when it was last looked at. */
export const newChapters = (t: TrackedPhoneSeries, latest: number): number => Math.max(0, latest - t.known)

/** Notes what was just seen of a tracked series. */
export function noteSeen(list: TrackedPhoneSeries[], url: string, seen: { known?: number; lastRead?: string; title?: string; cover?: string }, now = Date.now()): TrackedPhoneSeries[] {
  const change: Partial<TrackedPhoneSeries> = {}
  if (seen.known !== undefined) change.known = seen.known
  if (seen.lastRead !== undefined) change.lastRead = seen.lastRead
  if (seen.title) change.title = seen.title
  if (seen.cover) change.cover = seen.cover
  return update(list, url, change, now)
}

/** How many series are tracked on this phone; 0 outside the app, where they are not shown. */
export function usePhoneTrackedCount(): number {
  const { tracked } = usePhoneTracked()
  return canFetchList() ? tracked.length : 0
}
