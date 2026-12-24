// Reading a source's chapter in the app: which sites offer it, the chapter order carried from the series panel, and the pages to load ahead.
import { routeHref } from '../../router'
import type { StorageLike } from '../../components/sectionStorage'
import { isRecord, PREF_KEY_PREFIX, readPref, writePref } from '../../hooks/usePersistedState'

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
    const raw = readPref<unknown>(storage, lastKey(source, series), null) as { at?: unknown; title?: unknown; site?: unknown } | null
    if (cut < 1 || !place || typeof raw?.at !== 'number') return []
    const info = isReadInfo(raw) ?? loadReadInfo(storage, source, series)
    return [{ ...place, source, series, at: raw.at, title: info?.title || series, site: info?.site || source }]
  }).sort((a, b) => b.at - a.at)
}

export function loadLastRead(storage: Pick<StorageLike, 'getItem'> | null, source: string, series: string): LastRead | null {
  const raw = readPref<unknown>(storage, lastKey(source, series), null) as Partial<LastRead> | null
  return raw && typeof raw.chapter === 'string' && raw.chapter && Number.isInteger(raw.page) && (raw.page as number) >= 1
    ? { chapter: raw.chapter, page: raw.page as number }
    : null
}
