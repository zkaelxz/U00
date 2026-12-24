import { isRecord, readPref } from './hooks/usePersistedState'
import { accountStorage, changeAccountPref } from './hooks/useSession'
import { isSite } from './phoneTracked'

/** What was read of one series on this phone, kept in this phone's storage. */
/** Chapter addresses, and when each was marked; `true` is a bookmark from before the time was kept. */
export type Marks = Record<string, number | true>

export interface SeriesReads {
  /** Chapter address to the time it was finished. */
  read: Record<string, number>
  /** The chapter last opened. */
  last: string
  lastAt: number
  /** When anything about this series' marks last changed, for syncing with the PC. */
  at?: number
  /** Bookmarked chapters. */
  marked?: Marks
  /** What was marked unread or lost its bookmark, and when: another phone may still have the mark. */
  unread?: Record<string, number>
  unmarked?: Record<string, number>
  /** What History needs to reopen the series; set when a chapter is opened. */
  info?: SeriesInfo
  /** Where the series was moved to (phoneMigrate.ts). Its marks went along, so History lists it there only. */
  movedTo?: string
  /** With movedTo: the chapters it was known to have, for tracking it again. */
  known?: number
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
  (v.at === undefined || typeof v.at === 'number') && [v.marked, v.unread, v.unmarked].every((m) => m === undefined || isRecord(m)) &&
  (v.movedTo === undefined || typeof v.movedTo === 'string') && (v.known === undefined || typeof v.known === 'number')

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

/** One series' marks, empty when it was never opened here. */
export const readsOf = (all: PhoneReads, url: string): SeriesReads => all[url] ?? { read: {}, last: '', lastAt: 0 }

/** Changes the marks in what is stored now, so a tap made while a page loaded is not undone. */
export const changeReads = (to: (all: PhoneReads) => PhoneReads): PhoneReads =>
  changeAccountPref<PhoneReads>(READS_KEY, {}, parseReads, (all) => capSeries(to(all)))

const change = (url: string, to: (mine: SeriesReads) => SeriesReads): PhoneReads =>
  changeReads((all) => ({ ...all, [url]: to(readsOf(all, url)) }))

/** Notes that a chapter was opened. A series read here again after a move is back in History. */
export function recordOpen(url: string, chapter: string, now = Date.now(), info?: SeriesInfo): PhoneReads {
  return change(url, (mine) => ({ ...mine, last: chapter, lastAt: now, at: now, info: info ?? mine.info, movedTo: undefined }))
}

export const asTimes = (marks: Marks = {}): Record<string, number> =>
  Object.fromEntries(Object.entries(marks).map(([chapter, at]) => [chapter, Number(at)]))

/** Takes chapters out of one list of marks and into its opposite. The new time is after every earlier one even when
 * that is from a phone whose clock is ahead: a sync keeps the later one. */
function moveMarks(chapters: string[], from: Marks | undefined, to: Marks | undefined, now: number) {
  const [left, moved] = [asTimes(from), asTimes(to)]
  for (const c of chapters) {
    moved[c] = Math.max(now, (left[c] ?? 0) + 1, moved[c] ?? 0)
    delete left[c]
  }
  return { left, moved }
}

/** Notes that a chapter was read to its end. */
export function recordRead(url: string, chapter: string, now = Date.now()): PhoneReads {
  return change(url, (mine) => {
    const { left: unread, moved: read } = moveMarks([chapter], mine.unread, mine.read, now)
    return { ...mine, read, unread, last: chapter, lastAt: now, at: now }
  })
}

/** Marks chapters read or unread by hand. Leaves "last opened" alone so History only shows what was opened. */
export function setRead(url: string, chapters: string[], on: boolean, now = Date.now()): PhoneReads {
  return change(url, (mine) => {
    if (on) {
      const { left: unread, moved: read } = moveMarks(chapters.filter((c) => !mine.read[c]), mine.unread, mine.read, now)
      return { ...mine, read, unread, at: now }
    }
    const { left: read, moved: unread } = moveMarks(chapters, mine.read, mine.unread, now)
    return { ...mine, read, unread, at: now }
  })
}

export function toggleMark(url: string, chapter: string): PhoneReads {
  // Settled by what the person saw when they pressed it.
  const on = !isMarked(loadReads()[url], chapter)
  const at = Date.now()
  return change(url, (mine) => {
    if (on) {
      const { left: unmarked, moved: marked } = moveMarks([chapter], mine.unmarked, mine.marked, at)
      return { ...mine, marked, unmarked, at }
    }
    const { left: marked, moved: unmarked } = moveMarks([chapter], mine.marked, mine.unmarked, at)
    return { ...mine, marked, unmarked, at }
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
    .filter(([, r]) => r.info && r.lastAt > 0 && !r.movedTo)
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
