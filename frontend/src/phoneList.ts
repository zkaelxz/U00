/** Asks the Android app to read a site's list page in its hidden web view, which the site's browser check lets through. */
export type PhoneCard = { url: string; title: string; cover: string; badge: string }
export type PhonePage = { shape: string; cards: PhoneCard[] }

export type PhoneChapter = { url: string; title: string; badge: string }
export type PhoneSeries = { title: string; cover: string; summary: string; total: number; chapters: PhoneChapter[] }

type ListBridge = {
  fetchList?: (key: string, id: string, url: string) => void
  // Added after fetchList: an older app build lacks it.
  fetchSeries?: (key: string, id: string, url: string) => void
}
type ListWindow = Window & {
  BaiheShell?: ListBridge
  __baiheSaveKey?: unknown
  __baiheListDone?: (id: string, json: string) => void
  __baiheSeriesDone?: (id: string, json: string) => void
}

// The app gives up on a list after 30 s and answers empty; this only covers an app that never answers.
const WAIT_MS = 40_000
const waiting = new Map<string, (page: PhonePage) => void>()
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
export function fetchPhoneList(url: string): Promise<PhonePage> {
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
export function fetchPhoneSeries(url: string): Promise<PhoneSeries> {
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
    const timer = setTimeout(() => { waitingSeries.delete(id); resolve(EMPTY_SERIES) }, WAIT_MS)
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
