import { syncRecipes } from './phoneRecipes'

/** Asks the Android app to read a site's list page in its hidden web view, which the site's browser check lets through. */
export type PhoneCard = { url: string; title: string; cover: string; badge: string }
export type PhonePage = { shape: string; cards: PhoneCard[] }

/** How many pictures the phone found for a chapter; their addresses stay in the app and are asked for by number. */
export type PhoneChapterPages = { id: string; count: number; complete: boolean }
export type PhoneChapter = { url: string; title: string; badge: string }
export type PhoneSeries = { title: string; cover: string; summary: string; total: number; chapters: PhoneChapter[] }

type ListBridge = {
  fetchList?: (key: string, id: string, url: string) => void
  // Added after fetchList: an older app build lacks it.
  fetchSeries?: (key: string, id: string, url: string) => void
  fetchChapter?: (key: string, id: string, url: string) => void
}
type ListWindow = Window & {
  BaiheShell?: ListBridge
  __baiheSaveKey?: unknown
  __baiheListDone?: (id: string, json: string) => void
  __baiheSeriesDone?: (id: string, json: string) => void
  __baiheChapterDone?: (id: string, json: string) => void
}

// The app gives up on a list after 30 s and answers empty; this only covers an app that never answers.
const WAIT_MS = 40_000
// A long series is read in parts, one press of its "Load more" button at a time.
const SERIES_WAIT_MS = 95_000
const waiting = new Map<string, (page: PhonePage) => void>()
const waitingChapter = new Map<string, (pages: PhoneChapterPages) => void>()
const waitingSeries = new Map<string, (series: PhoneSeries) => void>()
let counter = 0

const EMPTY: PhonePage = { shape: '', cards: [] }

/** True in an app build that has the list call and handed this page its key. */
export function canFetchList(): boolean {
  if (typeof window === 'undefined') return false
  const w = window as ListWindow
  return typeof w.BaiheShell?.fetchList === 'function' && typeof w.__baiheSaveKey === 'string'
}

function readPage(json: string): PhonePage {
  try {
    const raw = JSON.parse(json) as { shape?: unknown; cards?: unknown }
    const cards = Array.isArray(raw.cards) ? raw.cards : []
    return {
      shape: typeof raw.shape === 'string' ? raw.shape : '',
      cards: cards.flatMap((c): PhoneCard[] => {
        const o = c as Record<string, unknown>
        return typeof o?.url === 'string' && typeof o.title === 'string'
          ? [{ url: o.url, title: o.title, cover: typeof o.cover === 'string' ? o.cover : '', badge: typeof o.badge === 'string' ? o.badge : '' }]
          : []
      }),
    }
  } catch {
    return EMPTY
  }
}

function install(w: ListWindow): void {
  // An answer for an id nobody waits for (a page that was left) is dropped.
  w.__baiheListDone = (id, json) => {
    const done = waiting.get(id)
    if (!done) return
    waiting.delete(id)
    done(readPage(json))
  }
}

/** The cards the phone read off `url`; an empty page when it could not read any. */
export const fetchPhoneList = (url: string): Promise<PhonePage> => syncRecipes().then(() => loadList(url))

function loadList(url: string): Promise<PhonePage> {
  if (!canFetchList()) return Promise.resolve(EMPTY)
  const w = window as ListWindow
  install(w)
  const id = `list-${Date.now()}-${++counter}`
  return new Promise((resolve) => {
    const timer = setTimeout(() => { waiting.delete(id); resolve(EMPTY) }, WAIT_MS)
    waiting.set(id, (page) => { clearTimeout(timer); resolve(page) })
    try {
      // Read again: the app hands out a new key on each page load.
      w.BaiheShell?.fetchList?.(String(w.__baiheSaveKey), id, url)
    } catch {
      clearTimeout(timer)
      waiting.delete(id)
      resolve(EMPTY)
    }
  })
}

const EMPTY_SERIES: PhoneSeries = { title: '', cover: '', summary: '', total: 0, chapters: [] }

/** True in an app build that can also read a title's series page. */
export const canFetchSeries = (): boolean => canFetchList() && typeof (window as ListWindow).BaiheShell?.fetchSeries === 'function'

function readSeries(json: string): PhoneSeries {
  try {
    const raw = JSON.parse(json) as Record<string, unknown>
    const text = (v: unknown) => (typeof v === 'string' ? v : '')
    const chapters = Array.isArray(raw.chapters) ? raw.chapters : []
    return {
      title: text(raw.title),
      cover: text(raw.cover),
      summary: text(raw.summary),
      total: typeof raw.total === 'number' && raw.total > 0 ? raw.total : 0,
      chapters: chapters.flatMap((c): PhoneChapter[] => {
        const o = c as Record<string, unknown>
        return typeof o?.url === 'string' && typeof o.title === 'string' ? [{ url: o.url, title: o.title, badge: text(o.badge) }] : []
      }),
    }
  } catch {
    return EMPTY_SERIES
  }
}

/** The title's details and the chapters the phone read off its series page; empty when it could not read any. */
export const fetchPhoneSeries = (url: string): Promise<PhoneSeries> => syncRecipes().then(() => loadSeries(url))

function loadSeries(url: string): Promise<PhoneSeries> {
  if (!canFetchSeries()) return Promise.resolve(EMPTY_SERIES)
  const w = window as ListWindow
  w.__baiheSeriesDone = (id, json) => {
    const done = waitingSeries.get(id)
    if (!done) return
    waitingSeries.delete(id)
    done(readSeries(json))
  }
  const id = `series-${Date.now()}-${++counter}`
  return new Promise((resolve) => {
    const timer = setTimeout(() => { waitingSeries.delete(id); resolve(EMPTY_SERIES) }, SERIES_WAIT_MS)
    waitingSeries.set(id, (series) => { clearTimeout(timer); resolve(series) })
    try {
      w.BaiheShell?.fetchSeries?.(String(w.__baiheSaveKey), id, url)
    } catch {
      clearTimeout(timer)
      waitingSeries.delete(id)
      resolve(EMPTY_SERIES)
    }
  })
}

const NO_PAGES: PhoneChapterPages = { id: '', count: 0, complete: false }

/** True in an app build that can also find a chapter's pictures. */
export const canFetchChapter = (): boolean => canFetchList() && typeof (window as ListWindow).BaiheShell?.fetchChapter === 'function'

/** The path the app serves picture `n` (from 0) of a chapter read as `id`. */
export const phonePagePath = (id: string, n: number): string => `/phone-page/${encodeURIComponent(id)}/${n}`

// A chapter read can take the app up to 2 minutes (it scrolls the page to load every picture).
const CHAPTER_WAIT_MS = 130_000

/** Asks the phone to find a chapter's pictures; `count` 0 when it found none. */
export const fetchPhoneChapter = (url: string): Promise<PhoneChapterPages> => syncRecipes().then(() => loadChapter(url))

function loadChapter(url: string): Promise<PhoneChapterPages> {
  if (!canFetchChapter()) return Promise.resolve(NO_PAGES)
  const w = window as ListWindow
  w.__baiheChapterDone = (id, json) => {
    const done = waitingChapter.get(id)
    if (!done) return
    waitingChapter.delete(id)
    try {
      const raw = JSON.parse(json) as { count?: unknown; complete?: unknown }
      done({ id, count: typeof raw.count === 'number' && raw.count > 0 ? Math.floor(raw.count) : 0, complete: raw.complete === true })
    } catch {
      done(NO_PAGES)
    }
  }
  const id = `chapter-${Date.now()}-${++counter}`
  return new Promise((resolve) => {
    const timer = setTimeout(() => { waitingChapter.delete(id); resolve(NO_PAGES) }, CHAPTER_WAIT_MS)
    waitingChapter.set(id, (pages) => { clearTimeout(timer); resolve(pages) })
    try {
      w.BaiheShell?.fetchChapter?.(String(w.__baiheSaveKey), id, url)
    } catch {
      clearTimeout(timer)
      waitingChapter.delete(id)
      resolve(NO_PAGES)
    }
  })
}

const numbersIn = (text = ''): number[] => (text.match(/\d+(?:\.\d+)?/g) ?? []).map(Number)

/** +1 when the list runs oldest first, -1 when newest first, 0 when the titles do not say. */
export function listStep(chapters: { title: string }[]): number {
  const numbered = chapters.filter((c) => /\d/.test(c.title))
  const first = numbersIn(numbered.at(0)?.title)
  const last = numbersIn(numbered.at(-1)?.title)
  // "Vol.1 Ch.10" and "Vol.1 Ch.1" differ only in the second number.
  const at = first.findIndex((n, i) => i < last.length && n !== last[i])
  if (at < 0) return 0
  return first[at] < last[at] ? 1 : -1
}

/** Whether a title has every word typed in it, in any case; an empty box matches all. */
export const titleMatches = (title: string, typed: string): boolean => {
  const words = typed.toLowerCase().split(/\s+/).filter(Boolean)
  const t = title.toLowerCase()
  return words.every((w) => t.includes(w))
}

/** The lists a site has, Popular first. A site saved before the two lists existed has only `url`, which was its Popular list. */
export function phoneLists(site: { url: string; popular_url?: string; latest_url?: string }): [string, string][] {
  const all: [string, string][] = [['Popular', site.popular_url || (site.latest_url ? '' : site.url)], ['Latest', site.latest_url ?? '']]
  return all.filter(([, u]) => u !== '')
}
