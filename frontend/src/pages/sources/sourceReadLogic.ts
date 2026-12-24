// Reading a source's chapter in the app: which sites offer it, the chapter order carried from the series panel, and the pages to load ahead.
import { routeHref } from '../../router'
import type { StorageLike } from '../../components/sectionStorage'
import { readPref, writePref } from '../../hooks/usePersistedState'

import { inRenderWindow } from '../comic/comicLogic'

// Mirrors READER_SOURCES in services/sources_reader_service.py; the server refuses any other site.
export const READABLE_SOURCES = ['mangak', 'rawkuma']
export const READ_AHEAD = 3

export type ReadChapter = { id: string; title: string }

export const canReadInApp = (source: string) => READABLE_SOURCES.includes(source)

export const sourceReadHref = (source: string, series: string, chapter: string, page: number | null = null) =>
  routeHref({ name: 'source-read', source, series, chapter, page })

const listKey = (source: string, series: string) => `sources.readList.${source}/${series}`

/** The series panel hands its chapter order to the reader, which has no chapter list of its own. */
export function saveReadList(storage: StorageLike | null, source: string, series: string, chapters: ReadChapter[]): boolean {
  return writePref(storage, listKey(source, series), chapters.map((c) => ({ id: c.id, title: c.title })))
}

export function loadReadList(storage: StorageLike | null, source: string, series: string): ReadChapter[] {
  const raw = readPref<unknown>(storage, listKey(source, series), [])
  if (!Array.isArray(raw)) return []
  return raw.flatMap((c): ReadChapter[] =>
    c && typeof c.id === 'string' && c.id && typeof c.title === 'string' ? [{ id: c.id, title: c.title }] : [])
}

export function neighbours(list: ReadChapter[], chapter: string): { prev: ReadChapter | null; next: ReadChapter | null; title: string } {
  const i = list.findIndex((c) => c.id === chapter)
  if (i < 0) return { prev: null, next: null, title: chapter }
  return { prev: list[i - 1] ?? null, next: list[i + 1] ?? null, title: list[i].title || chapter }
}

/** The 1-based pages after `current` worth loading before the reader gets there. */
export function pagesAhead(current: number, count: number): number[] {
  return Array.from({ length: READ_AHEAD }, (_, k) => current + 1 + k).filter((n) => n <= count)
}

// Every held page asks the PC at once, and the PC refuses past its waiting cap (_MAX_WAITING_PER_OWNER, 8), so the
// strip holds fewer than the comic viewer does: this many each side of the current page.
const HOLD_RADIUS = 3

/** Whether a page of the long strip holds its picture. */
export const holdsPicture = (n: number, current: number): boolean => inRenderWindow(n, current, HOLD_RADIUS)

export type LastRead = { chapter: string; page: number }

const lastKey = (source: string, series: string) => `sources.lastRead.${source}/${series}`

/** Where this browser stopped in a series read in the app, so the series page can offer Resume. */
export function saveLastRead(storage: StorageLike | null, source: string, series: string, at: LastRead): boolean {
  return writePref(storage, lastKey(source, series), at)
}

export function loadLastRead(storage: StorageLike | null, source: string, series: string): LastRead | null {
  const raw = readPref<unknown>(storage, lastKey(source, series), null) as Partial<LastRead> | null
  return raw && typeof raw.chapter === 'string' && raw.chapter && Number.isInteger(raw.page) && (raw.page as number) >= 1
    ? { chapter: raw.chapter, page: raw.page as number }
    : null
}

type SeriesKey = { source: string; series_id: string }

/**
 * After a series moved to another source: this browser's place follows to the matching chapter, at the same page.
 * The old place is kept under the move's id, so undoing the move can put it back. A chapter the new source
 * doesn't have leaves the new series without a place rather than at a wrong one.
 */
export function moveLastRead(
  storage: StorageLike | null, from: SeriesKey, to: SeriesKey,
  done: { migration_id: number; pairs: { old_chapter_id: string; new_chapter_id: string }[] },
): void {
  const at = loadLastRead(storage, from.source, from.series_id)
  if (!at) return
  writePref(storage, `sources.moveUndo.${done.migration_id}`, { source: from.source, series_id: from.series_id, at })
  const chapter = done.pairs.find((p) => p.old_chapter_id === at.chapter)?.new_chapter_id
  if (chapter) saveLastRead(storage, to.source, to.series_id, { chapter, page: at.page })
  writePref(storage, lastKey(from.source, from.series_id), null)
}
