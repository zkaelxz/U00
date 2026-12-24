// Reading a source's chapter in the app: which sites offer it, the chapter order carried from the series panel, and the pages to load ahead.
import { routeHref } from '../../router'
import type { StorageLike } from '../../components/sectionStorage'
import { isRecord, PREF_KEY_PREFIX, readPref, writePref } from '../../hooks/usePersistedState'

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

export type ReadInfo = { title: string; site: string }

const infoKey = (source: string, series: string) => `sources.readInfo.${source}/${series}`

const isReadInfo = (v: unknown): ReadInfo | null =>
  isRecord(v) && typeof v.title === 'string' && typeof v.site === 'string' ? { title: v.title, site: v.site } : null

/** The reader has only ids, so the pages that link to it leave the series' name and site for Read online. */
export function saveReadInfo(storage: StorageLike | null, source: string, series: string, info: ReadInfo): boolean {
  return writePref(storage, infoKey(source, series), info)
}

const loadReadInfo = (storage: Pick<StorageLike, 'getItem'> | null, source: string, series: string) =>
  readPref<ReadInfo | null>(storage, infoKey(source, series), null, isReadInfo)

/** Where this browser stopped in a series read in the app, so the series page can offer Resume. */
export function saveLastRead(storage: StorageLike | null, source: string, series: string, at: LastRead, now = Date.now()): boolean {
  return writePref(storage, lastKey(source, series), { ...at, at: now, ...loadReadInfo(storage, source, series) })
}

// 0 for a place saved before reads were timed.
function readAt(storage: Pick<StorageLike, 'getItem'> | null, source: string, series: string): number {
  const raw = readPref<unknown>(storage, lastKey(source, series), null)
  return isRecord(raw) && typeof raw.at === 'number' ? raw.at : 0
}

export type WebRead = LastRead & ReadInfo & { source: string; series: string; at: number }

/** Every series read in this browser, newest first. Places saved without a time have no day to file under and are left out. */
export function listWebReads(storage: Pick<Storage, 'length' | 'key' | 'getItem'> | null): WebRead[] {
  if (!storage) return []
  const prefix = PREF_KEY_PREFIX + lastKey('', '').slice(0, -1)
  const keys = Array.from({ length: storage.length }, (_, i) => storage.key(i))
  return keys.flatMap((key): WebRead[] => {
    if (!key?.startsWith(prefix)) return []
    const name = key.slice(prefix.length)
    const cut = name.indexOf('/')
    const source = name.slice(0, cut)
    const series = name.slice(cut + 1)
    const place = loadLastRead(storage, source, series)
    const at = readAt(storage, source, series)
    if (cut < 1 || !place || !at) return []
    const info = isReadInfo(readPref<unknown>(storage, lastKey(source, series), null)) ?? loadReadInfo(storage, source, series)
    return [{ ...place, source, series, at, title: info?.title || series, site: info?.site || source }]
  }).sort((a, b) => b.at - a.at)
}

const asPlace = (raw: unknown): LastRead | null =>
  isRecord(raw) && typeof raw.chapter === 'string' && raw.chapter && Number.isInteger(raw.page) && (raw.page as number) >= 1
    ? { chapter: raw.chapter, page: raw.page as number }
    : null

export function loadLastRead(storage: Pick<StorageLike, 'getItem'> | null, source: string, series: string): LastRead | null {
  return asPlace(readPref<unknown>(storage, lastKey(source, series), null))
}

type SeriesKey = { source: string; series_id: string }

const moveKey = (id: number) => `sources.moveUndo.${id}`

/**
 * After a series moved to another source: this browser's place follows to the matching chapter, at the same page.
 * The old place is kept under the move's id, so undoing the move can put it back. A chapter the new source
 * doesn't have leaves the new series without a place rather than at a wrong one. `info` names the new series.
 */
export function moveLastRead(
  storage: StorageLike | null, from: SeriesKey, to: SeriesKey,
  done: { migration_id: number; pairs: { old_chapter_id: string; new_chapter_id: string }[] }, info: ReadInfo,
): void {
  const at = loadLastRead(storage, from.source, from.series_id)
  if (!at) return
  // A move is not a read, so the place keeps its old time in Read online.
  const time = readAt(storage, from.source, from.series_id)
  writePref(storage, moveKey(done.migration_id), { source: from.source, series_id: from.series_id, at, time })
  const moved = new Map(done.pairs.map((p) => [p.old_chapter_id, p.new_chapter_id]))
  const chapter = moved.get(at.chapter)
  // Someone may have read on at the new source before moving the series there.
  if (chapter && readAt(storage, to.source, to.series_id) <= time) {
    saveReadInfo(storage, to.source, to.series_id, info)
    // Without a list of the new source's own, the old names are the only ones there are to show.
    if (loadReadList(storage, to.source, to.series_id).length === 0) {
      saveReadList(storage, to.source, to.series_id, loadReadList(storage, from.source, from.series_id)
        .flatMap((c) => { const id = moved.get(c.id); return id ? [{ id, title: c.title }] : [] }))
    }
    saveLastRead(storage, to.source, to.series_id, { chapter, page: at.page }, time)
  }
  writePref(storage, lastKey(from.source, from.series_id), null)
}

/** Undoes moveLastRead. A place reached on either source since the move stays as it is. */
export function undoMoveLastRead(storage: StorageLike | null, to: SeriesKey, id: number): void {
  const kept = readPref<unknown>(storage, moveKey(id), null)
  if (!isRecord(kept) || typeof kept.source !== 'string' || typeof kept.series_id !== 'string') return
  const at = asPlace(kept.at)
  const time = typeof kept.time === 'number' ? kept.time : readAt(storage, to.source, to.series_id)
  if (at && !loadLastRead(storage, kept.source, kept.series_id)) saveLastRead(storage, kept.source, kept.series_id, at, time)
  if (readAt(storage, to.source, to.series_id) === time) writePref(storage, lastKey(to.source, to.series_id), null)
  writePref(storage, moveKey(id), null)
}
