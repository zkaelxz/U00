import type { PhoneSeries } from './phoneList'

/** The last series opened on this phone, kept so a title opens at once while the site is asked again quietly. */

const DB = 'baihe.phoneSeries'
const STORE = 'series'
export const MAX_SERIES = 50
export const KEEP_MS = 30 * 24 * 3600 * 1000

export type CachedSeries = { url: string; at: number; series: PhoneSeries }

/** Entries to drop: older than KEEP_MS, then the oldest beyond MAX_SERIES. */
export function staleUrls(all: CachedSeries[], now: number): string[] {
  const live = all.filter((e) => now - e.at <= KEEP_MS).sort((a, b) => b.at - a.at)
  const keep = new Set(live.slice(0, MAX_SERIES).map((e) => e.url))
  return all.filter((e) => !keep.has(e.url)).map((e) => e.url)
}

function open(): Promise<IDBDatabase | null> {
  return new Promise((resolve) => {
    try {
      const req = indexedDB.open(DB, 1)
      req.onupgradeneeded = () => { req.result.createObjectStore(STORE, { keyPath: 'url' }) }
      req.onsuccess = () => resolve(req.result)
      req.onerror = () => resolve(null)
    } catch { resolve(null) }
  })
}

const done = (tx: IDBTransaction) => new Promise<void>((resolve) => { tx.oncomplete = () => resolve(); tx.onerror = () => resolve(); tx.onabort = () => resolve() })

export async function readCachedSeries(url: string): Promise<CachedSeries | null> {
  const db = await open()
  if (!db) return null
  return new Promise((resolve) => {
    try {
      const req = db.transaction(STORE).objectStore(STORE).get(url)
      req.onsuccess = () => resolve((req.result as CachedSeries | undefined) ?? null)
      req.onerror = () => resolve(null)
    } catch { resolve(null) }
  })
}

export async function writeCachedSeries(url: string, series: PhoneSeries, now = Date.now()): Promise<void> {
  if (series.chapters.length === 0) return
  const db = await open()
  if (!db) return
  try {
    const all = await new Promise<CachedSeries[]>((resolve) => {
      const req = db.transaction(STORE).objectStore(STORE).getAll()
      req.onsuccess = () => resolve(req.result as CachedSeries[])
      req.onerror = () => resolve([])
    })
    const tx = db.transaction(STORE, 'readwrite')
    const store = tx.objectStore(STORE)
    store.put({ url, at: now, series } satisfies CachedSeries)
    for (const gone of staleUrls([...all.filter((e) => e.url !== url), { url, at: now, series }], now)) store.delete(gone)
    await done(tx)
  } catch { /* a full or blocked store only costs the instant open */ }
}
