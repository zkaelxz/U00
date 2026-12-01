/** Asks the Android app to read a site's list page in its hidden web view, which the site's browser check lets through. */
export type PhoneCard = { url: string; title: string; cover: string; badge: string }
export type PhonePage = { shape: string; cards: PhoneCard[] }

type ListBridge = { fetchList?: (key: string, id: string, url: string) => void }
type ListWindow = Window & {
  BaiheShell?: ListBridge
  __baiheSaveKey?: unknown
  __baiheListDone?: (id: string, json: string) => void
}

// The app gives up on a list after 30 s and answers empty; this only covers an app that never answers.
const WAIT_MS = 40_000
const waiting = new Map<string, (page: PhonePage) => void>()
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
