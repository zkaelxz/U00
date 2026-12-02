/** Covers the phone app loads itself (the PC's own request is turned away by the site); the app serves them at /phone-page/cv<id>/<n>. */

type CoverBridge = { registerCovers?: (key: string, id: string, referer: string, urlsJson: string) => void }
type CoverWindow = Window & { BaiheShell?: CoverBridge; __baiheSaveKey?: unknown }

/** Per source; a list longer than this stops using the phone route so a number never points at the wrong picture. */
export const MAX_PHONE_COVERS = 300

export type PhoneCoverEntry = { source: string; url?: string; cover_url: string; phone_cover?: boolean }

/** What the app takes as the list's id: two sources that clean to the same text would share a list. */
const idOf = (source: string) => source.replace(/[^a-z0-9]/g, '').slice(0, 24)

const lists = new Map<string, string[]>()
const sent = new Map<string, number>()

export function phoneCoversAvailable(w: CoverWindow = window): boolean {
  return typeof w.BaiheShell?.registerCovers === 'function' && typeof w.__baiheSaveKey === 'string'
}

/** The site's own address as the referer a hotlink check expects, or '' when the page link is not https. */
export function refererOf(pageUrl: string | undefined): string {
  try {
    const u = new URL(pageUrl ?? '')
    return u.protocol === 'https:' ? `${u.origin}/` : ''
  } catch {
    return ''
  }
}

/** The app's address for this cover, or null when the PC route should be used (old app, no flag, a full list). */
export function phoneCoverSrc(entry: PhoneCoverEntry, w: CoverWindow = window): string | null {
  if (!entry.phone_cover || !entry.cover_url.startsWith('https://') || !phoneCoversAvailable(w)) return null
  const referer = refererOf(entry.url)
  if (!referer) return null
  const id = idOf(entry.source)
  if (!id) return null
  const urls = lists.get(id) ?? []
  let at = urls.indexOf(entry.cover_url)
  if (at < 0) {
    if (urls.length >= MAX_PHONE_COVERS) return null
    urls.push(entry.cover_url)
    lists.set(id, urls)
    at = urls.length - 1
  }
  if ((sent.get(id) ?? 0) !== urls.length) {
    // The whole list is sent again: the app keeps one list per source, numbered in the order given.
    w.BaiheShell?.registerCovers?.(String(w.__baiheSaveKey), id, referer, JSON.stringify(urls))
    sent.set(id, urls.length)
  }
  return `/phone-page/cv${id}/${at}`
}

export function resetPhoneCovers(): void {
  lists.clear()
  sent.clear()
}
