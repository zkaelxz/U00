import { browserStorage, readPref, writePref } from './hooks/usePersistedState'

/** What was read of one series on this phone, kept in this phone's storage. */
export interface SeriesReads {
  /** Chapter address to the time it was finished. */
  read: Record<string, number>
  /** The chapter last opened. */
  last: string
  lastAt: number
}

export type PhoneReads = Record<string, SeriesReads>

const KEY = 'browse.phoneReads'
// A phone that reads for years would otherwise grow this without end; the longest-ago series go first.
const MAX_SERIES = 300

export const loadReads = (): PhoneReads => readPref<PhoneReads>(browserStorage(), KEY, {})

function save(all: PhoneReads): PhoneReads {
  const urls = Object.keys(all)
  let kept = all
  if (urls.length > MAX_SERIES) {
    const newest = urls.sort((a, b) => all[b].lastAt - all[a].lastAt).slice(0, MAX_SERIES)
    kept = Object.fromEntries(newest.map((u) => [u, all[u]]))
  }
  writePref(browserStorage(), KEY, kept)
  return kept
}

const entry = (all: PhoneReads, url: string): SeriesReads => all[url] ?? { read: {}, last: '', lastAt: 0 }

/** Notes that a chapter was opened. Works from what is stored now, so a tap made while a page loaded is not undone. */
export function recordOpen(url: string, chapter: string, now = Date.now()): PhoneReads {
  const all = loadReads()
  return save({ ...all, [url]: { ...entry(all, url), last: chapter, lastAt: now } })
}

/** Notes that a chapter was read to its end. */
export function recordRead(url: string, chapter: string, now = Date.now()): PhoneReads {
  const all = loadReads()
  const mine = entry(all, url)
  return save({ ...all, [url]: { read: { ...mine.read, [chapter]: now }, last: chapter, lastAt: now } })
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
