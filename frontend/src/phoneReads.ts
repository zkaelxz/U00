import { isRecord, readPref } from './hooks/usePersistedState'
import { accountStorage, changeAccountPref } from './hooks/useSession'
import { isSite } from './phoneTracked'

/** What was read of one series on this phone, kept in this phone's storage. */
export interface SeriesReads {
  /** Chapter address to the time it was finished. */
  read: Record<string, number>
  /** The chapter last opened. */
  last: string
  lastAt: number
  /** When anything about this series' marks last changed, for syncing with the PC. */
  at?: number
  /** Bookmarked chapter addresses. */
  marked?: Record<string, true>
  /** What History needs to reopen the series; set when a chapter is opened. */
  info?: SeriesInfo
}

export interface SeriesInfo {
  title: string
  cover: string
  site: { name: string; url: string; lang: string; popular_url?: string; latest_url?: string }
  chapter: string
}

export type PhoneReads = Record<string, SeriesReads>

export const READS_KEY = 'browse.phoneReads'
// A phone that reads for years would otherwise grow this without end; the longest-ago series go first.
const MAX_SERIES = 300

const isSeriesReads = (v: unknown): v is SeriesReads =>
  isRecord(v) && isRecord(v.read) && typeof v.last === 'string' && typeof v.lastAt === 'number' &&
  (v.at === undefined || typeof v.at === 'number') && (v.marked === undefined || isRecord(v.marked))

const isInfo = (v: unknown): boolean =>
  isRecord(v) && typeof v.title === 'string' && typeof v.cover === 'string' && typeof v.chapter === 'string' && isSite(v.site)

/** A bad series is left out on its own; bad History details are dropped without losing that series' read marks. */
export function parseReads(raw: unknown): PhoneReads | null {
  if (!isRecord(raw)) return null
  return Object.fromEntries(Object.entries(raw).flatMap(([url, r]): [string, SeriesReads][] => {
    if (!isSeriesReads(r)) return []
    if (r.info === undefined || isInfo(r.info)) return [[url, r]]
    const rest = { ...r }
    delete rest.info
    return [[url, rest]]
  }))
}

export const loadReads = (): PhoneReads => readPref(accountStorage, READS_KEY, {}, parseReads)

function capSeries(all: PhoneReads): PhoneReads {
  const urls = Object.keys(all)
  if (urls.length <= MAX_SERIES) return all
  const newest = urls.sort((a, b) => all[b].lastAt - all[a].lastAt).slice(0, MAX_SERIES)
  return Object.fromEntries(newest.map((u) => [u, all[u]]))
}

const entry = (all: PhoneReads, url: string): SeriesReads => all[url] ?? { read: {}, last: '', lastAt: 0 }

/** Changes one series' marks in what is stored now, so a tap made while a page loaded is not undone. */
const change = (url: string, to: (mine: SeriesReads) => SeriesReads): PhoneReads =>
  changeAccountPref<PhoneReads>(READS_KEY, {}, parseReads, (all) => capSeries({ ...all, [url]: to(entry(all, url)) }))

/** Notes that a chapter was opened. */
export function recordOpen(url: string, chapter: string, now = Date.now(), info?: SeriesInfo): PhoneReads {
  return change(url, (mine) => ({ ...mine, last: chapter, lastAt: now, at: now, info: info ?? mine.info }))
}

/** Notes that a chapter was read to its end. */
export function recordRead(url: string, chapter: string, now = Date.now()): PhoneReads {
  return change(url, (mine) => ({ ...mine, read: { ...mine.read, [chapter]: now }, last: chapter, lastAt: now, at: now }))
}

/** Marks chapters read or unread by hand. Leaves "last opened" alone so History only shows what was opened. */
export function setRead(url: string, chapters: string[], on: boolean, now = Date.now()): PhoneReads {
  return change(url, (mine) => {
    const read = { ...mine.read }
    for (const c of chapters) {
      if (on) read[c] = read[c] ?? now
      else delete read[c]
    }
    return { ...mine, read, at: now }
  })
}

export function toggleMark(url: string, chapter: string): PhoneReads {
  // Settled by what the person saw when they pressed it.
  const on = !isMarked(loadReads()[url], chapter)
  const at = Date.now()
  return change(url, (mine) => {
    const marked = { ...mine.marked }
    if (on) marked[chapter] = true
    else delete marked[chapter]
    return { ...mine, marked, at }
  })
}

export const isMarked = (reads: SeriesReads | undefined, chapter: string): boolean => !!reads?.marked?.[chapter]

/** Addresses of the chapters read before `index`: with a newest-first list (step < 0) those are the ones after it. */
export function chaptersBefore(chapters: { url: string }[], index: number, step: number): string[] {
  const urls = chapters.map((c) => c.url)
  return step < 0 ? urls.slice(index + 1) : urls.slice(0, index)
}

export interface HistoryRow extends SeriesInfo { url: string; at: number }

/** Series opened on this phone, newest first; ones opened before History existed have no details and are left out. */
export function historyRows(all: PhoneReads): HistoryRow[] {
  return Object.entries(all)
    .filter(([, r]) => r.info && r.lastAt > 0)
    .map(([url, r]) => ({ ...(r.info as SeriesInfo), url, at: r.lastAt }))
    .sort((a, b) => b.at - a.at)
}

export const isRead = (reads: SeriesReads | undefined, chapter: string): boolean => !!reads?.read[chapter]

export const readCount = (reads: SeriesReads | undefined): number => Object.keys(reads?.read ?? {}).length

/** Chapters not yet read, from the site's chapter count. */
export const unreadChapters = (reads: SeriesReads | undefined, total: number): number => Math.max(0, total - readCount(reads))

/**
 * The chapter Resume opens: the first one not read, in the order the series is read. `step` is the list direction
 * (listStep): newest-first lists are read from the end. Null when every listed chapter is read.
 */
export function resumeTarget(chapters: { url: string }[], step: number, reads: SeriesReads | undefined): { index: number; fresh: boolean } | null {
  const order = chapters.map((_, i) => i)
  if (step < 0) order.reverse()
  const first = order.find((i) => !isRead(reads, chapters[i].url))
  if (first === undefined) return null
  return { index: first, fresh: readCount(reads) === 0 }
}
