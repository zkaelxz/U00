/*
 * Keeps the phone's followed titles and read marks on the PC too (api/routers/phone_sync_routes.py), so clearing the
 * browser's data loses nothing that was synced. The phone stays the working copy: it reads and writes its own storage,
 * and a sync only trades the rows that changed. The newest change of a followed title wins; the read marks of several
 * phones are put together chapter by chapter. Rows use a site id plus a path, never a full address.
 */
import { postJson } from './api/client'
import { listPhoneSites, type PhoneSiteRow } from './api/phoneSites'
import { browserStorage, isRecord, readPref, writePref } from './hooks/usePersistedState'
import { accountKnown } from './hooks/useSession'
import { GONE_KEY, TRACKED_KEY, capGone, parseGone, parseTracked, type TrackedPhoneSeries } from './phoneTracked'
import { READS_KEY, asTimes, parseReads, type Marks, type PhoneReads, type SeriesReads } from './phoneReads'

export type SyncRow = { key: string; kind: 'tracked' | 'reads'; payload: string; updated_ms: number; deleted: boolean }
type StoredRow = SyncRow & { seq: number }

const STATE_KEY = 'browse.phoneSync'
// Stays under the server's 256 KB per series, about 3000 chapters; a longer read list sends its newest marks.
const MAX_PAYLOAD_BYTES = 250_000
const MAX_KEY_PATH = 500
// The PC takes 32 MB in one call.
const ROWS_PER_CALL = 100

type State = { seq: number; pushed: number; sites?: number[] }

const bytes = (text: string): number => new TextEncoder().encode(text).length
const originOf = (url: string): string => { try { return new URL(url).origin } catch { return '' } }

/** The site a series address belongs to and its path, or null when no saved site shares its origin. */
export function locate(url: string, sites: PhoneSiteRow[]): { site: PhoneSiteRow; path: string } | null {
  const origin = originOf(url)
  const site = origin ? sites.find((s) => originOf(s.url) === origin) : undefined
  if (!site) return null
  const path = url.slice(origin.length)
  return path.startsWith('/') ? { site, path } : null
}

const keyFor = (kind: 'tracked' | 'reads', siteId: number, path: string) => `${kind === 'tracked' ? 't' : 'r'}:${siteId}:${path}`

// The PC refuses a key path with a space or control character or over 500 characters, so those never go up.
const safePath = (path: string): boolean => path.startsWith('/') && [...path].every((c) => c.charCodeAt(0) > 0x20 && c.charCodeAt(0) !== 0x7f)
function toPath(url: string, origin: string): string | null {
  if (!url.startsWith(origin) || url.charAt(origin.length) !== '/') return null
  const path = url.slice(origin.length)
  return path.length <= MAX_KEY_PATH && !path.includes('#') && safePath(path) ? path : null
}

/** An address on any saved site, as `<site id>:<path>`. */
function toSitePath(url: string, sites: PhoneSiteRow[]): string | undefined {
  const where = locate(url, sites)
  return where && toPath(url, originOf(url)) ? `${where.site.id}:${where.path}` : undefined
}

function fromSitePath(value: string, sites: PhoneSiteRow[]): string | undefined {
  const m = /^(\d+):(\/.*)$/.exec(value)
  const site = m && sites.find((s) => s.id === Number(m[1]))
  return site ? originOf(site.url) + m[2] : undefined
}

function readsPayload(r: SeriesReads, origin: string, title: string, sites: PhoneSiteRow[]): string {
  const newest = (marks?: Marks) => Object.entries(asTimes(marks))
    .flatMap(([u, at]) => { const p = toPath(u, origin); return p ? [[p, at] as const] : [] })
    .sort((a, b) => b[1] - a[1])
  const [read, unread, marked, unmarked] = [r.read, r.unread, r.marked, r.unmarked].map(newest)
  const build = (keep: number) => JSON.stringify({
    read: Object.fromEntries(read.slice(0, keep)),
    unread: unread.length > 0 ? Object.fromEntries(unread.slice(0, keep)) : undefined,
    marked: Object.fromEntries(marked.slice(0, 500)),
    unmarked: unmarked.length > 0 ? Object.fromEntries(unmarked.slice(0, 500)) : undefined,
    last: toPath(r.last, origin) ?? '',
    lastAt: r.lastAt,
    title,
    chapter: toPath(r.info?.chapter ?? '', origin) ?? '',
    movedTo: r.movedTo && toSitePath(r.movedTo, sites),
    known: r.movedTo && r.known,
  })
  let keep = Math.max(read.length, unread.length)
  let out = build(keep)
  while (bytes(out) > MAX_PAYLOAD_BYTES && keep > 0) { keep = Math.floor(keep / 2); out = build(keep) }
  return out
}

/** The rows this phone holds that changed after `since` (a local time in ms). */
export function buildRows(tracked: TrackedPhoneSeries[], gone: Record<string, number>, reads: PhoneReads, sites: PhoneSiteRow[], since: number): SyncRow[] {
  const rows: SyncRow[] = []
  for (const t of tracked) {
    // Entries from before stamps existed go up once.
    const at = t.at ?? 1
    const where = locate(t.url, sites)
    if (!where || !toPath(t.url, originOf(t.url)) || at <= since) continue
    const origin = originOf(t.url)
    const payload = JSON.stringify({ title: t.title, known: t.known, lastRead: toPath(t.lastRead, origin) ?? '' })
    rows.push({ key: keyFor('tracked', where.site.id, where.path), kind: 'tracked', payload, updated_ms: at, deleted: false })
  }
  for (const [url, r] of Object.entries(reads)) {
    const at = r.at ?? r.lastAt
    const where = locate(url, sites)
    if (!where || !toPath(url, originOf(url)) || at <= since) continue
    const title = tracked.find((t) => t.url === url)?.title ?? r.info?.title ?? ''
    rows.push({ key: keyFor('reads', where.site.id, where.path), kind: 'reads', payload: readsPayload(r, originOf(url), title, sites), updated_ms: at, deleted: false })
  }
  // Last: the PC forgets a removed series' marks unless they are newer, and those a move keeps are, once added to the PC's.
  const live = new Set(tracked.map((t) => t.url))
  for (const [url, at] of Object.entries(gone)) {
    const where = locate(url, sites)
    if (!where || !toPath(url, originOf(url)) || live.has(url) || at <= since) continue
    rows.push({ key: keyFor('tracked', where.site.id, where.path), kind: 'tracked', payload: '{}', updated_ms: at, deleted: true })
  }
  return rows
}

const parse = (payload: string): Record<string, unknown> => { try { const v = JSON.parse(payload); return v && typeof v === 'object' ? v : {} } catch { return {} } }
const text = (v: unknown): string => (typeof v === 'string' ? v : '')

function decodeKey(key: string): { kind: 'tracked' | 'reads'; siteId: number; path: string } | null {
  const m = /^([tr]):(\d+):(\/.*)$/.exec(key)
  return m ? { kind: m[1] === 't' ? 'tracked' : 'reads', siteId: Number(m[2]), path: m[3] } : null
}

/** Two copies of one series' marks as one, by the same rules as the PC's (merge_reads in sources/phone_sync.py). A chapter
 * missing from a copy says nothing: that phone may never have had it. */
export function mergeReads(mine: SeriesReads, theirs: SeriesReads): SeriesReads {
  const [older, newer] = (mine.at ?? mine.lastAt) > (theirs.at ?? theirs.lastAt) ? [theirs, mine] : [mine, theirs]
  const settle = (on: 'read' | 'marked', off: 'unread' | 'unmarked') => {
    const [marks, undone] = [on, off].map((name) => {
      const all = asTimes(older[name])
      for (const [c, at] of Object.entries(asTimes(newer[name]))) all[c] = Math.max(at, all[c] ?? 0)
      return all
    })
    return {
      [on]: Object.fromEntries(Object.entries(marks).filter(([c, at]) => at >= (undone[c] ?? 0))),
      [off]: Object.fromEntries(Object.entries(undone).filter(([c, at]) => at > (marks[c] ?? 0))),
    }
  }
  // An undone move leaves a place without a time, which takes the series out of Recently read.
  const place = older.lastAt > newer.lastAt && !(newer.last && !newer.lastAt) ? older : newer
  const info = place.info ?? older.info ?? newer.info
  return {
    ...newer, ...settle('read', 'unread'), ...settle('marked', 'unmarked'), last: place.last, lastAt: place.lastAt,
    info: info && { ...info, title: info.title || (older.info?.title ?? ''), cover: mine.info?.cover || info.cover },
  }
}

/** Folds the PC's rows into the phone's lists: a followed title replaces the phone's copy only when it is newer, and
 * read marks are added to the phone's own. */
export function applyRows(rows: StoredRow[], tracked: TrackedPhoneSeries[], gone: Record<string, number>, reads: PhoneReads, sites: PhoneSiteRow[]) {
  let nextTracked = tracked
  const nextGone = { ...gone }
  const nextReads = { ...reads }
  for (const row of rows) {
    const k = decodeKey(row.key)
    const site = k && sites.find((s) => s.id === k.siteId)
    if (!k || !site) continue
    const origin = originOf(site.url)
    const url = origin + k.path
    const p = parse(row.payload)
    if (k.kind === 'tracked') {
      const have = nextTracked.find((t) => t.url === url)
      if (row.deleted) {
        if (have && (have.at ?? 0) < row.updated_ms) nextTracked = nextTracked.filter((t) => t.url !== url)
        if ((nextGone[url] ?? 0) < row.updated_ms) nextGone[url] = row.updated_ms
      } else if (!have || (have.at ?? 0) < row.updated_ms) {
        if ((nextGone[url] ?? 0) >= row.updated_ms) continue
        const entry: TrackedPhoneSeries = {
          url, title: text(p.title), cover: have?.cover ?? '', site: { name: site.name, url: site.url, lang: site.lang, popular_url: site.popular_url, latest_url: site.latest_url },
          known: typeof p.known === 'number' ? p.known : 0, lastRead: text(p.lastRead) ? origin + text(p.lastRead) : '', at: row.updated_ms,
        }
        nextTracked = have ? nextTracked.map((t) => (t.url === url ? entry : t)) : [...nextTracked, entry]
        delete nextGone[url]
      }
    } else if (!row.deleted) {
      const abs = (path: unknown) => (text(path) ? origin + text(path) : '')
      const times = (marks: unknown) => Object.fromEntries(Object.entries(isRecord(marks) ? marks : {}).map(([path, at]) => [origin + path, Number(at) || 1]))
      const last = abs(p.last)
      // A site this phone does not list leaves the tag off: the series it was moved to is not here either.
      const movedTo = fromSitePath(text(p.movedTo), sites)
      const theirs: SeriesReads = {
        read: times(p.read), unread: times(p.unread), marked: times(p.marked), unmarked: times(p.unmarked),
        last, lastAt: Number(p.lastAt) || 0, at: row.updated_ms,
        info: last || movedTo ? { title: text(p.title), cover: '', site: { name: site.name, url: site.url, lang: site.lang, popular_url: site.popular_url, latest_url: site.latest_url }, chapter: abs(p.chapter) || last } : undefined,
        ...(movedTo && { movedTo, known: Number(p.known) || 0 }),
      }
      nextReads[url] = nextReads[url] ? mergeReads(nextReads[url], theirs) : theirs
    }
  }
  return { tracked: nextTracked, gone: nextGone, reads: nextReads }
}

let running: Promise<boolean> | null = null

/** Trades changes with the PC once; true when the phone's lists changed. Quiet when signed out or offline.
 * The lists go only to the account /me named, checked again after each wait because another tab can change it. */
export function syncPhone(): Promise<boolean> {
  if (running) return running
  running = run().catch(() => false).finally(() => { running = null })
  return running
}

async function run(): Promise<boolean> {
  if (!accountKnown()) return false
  const storage = browserStorage()
  const sites = await listPhoneSites()
  if (sites.length === 0 || !accountKnown()) return false
  const state = readPref<State>(storage, STATE_KEY, { seq: 0, pushed: 0 })
  const siteIds = sites.map((s) => s.id)
  // What belongs to a site that was not listed was passed over both ways, so a new one here starts everything over.
  const done = siteIds.every((id) => state.sites?.includes(id)) ? state : { seq: 0, pushed: 0 }
  const startedAt = Date.now()
  const tracked = readPref(storage, TRACKED_KEY, [], parseTracked)
  const gone = readPref(storage, GONE_KEY, {}, parseGone)
  const reads = readPref(storage, READS_KEY, {}, parseReads)
  const outgoing = buildRows(tracked, gone, reads, sites, done.pushed)
  let seq = done.seq
  let reset = false
  const incoming: StoredRow[] = []
  for (let i = 0; i === 0 || i < outgoing.length; i += ROWS_PER_CALL) {
    const answer = await postJson<{ rows: StoredRow[]; seq: number; reset: boolean }>('/api/sources/phone-sync', { since: seq, now: Date.now(), rows: outgoing.slice(i, i + ROWS_PER_CALL) })
    if (!accountKnown()) return false
    incoming.push(...answer.rows)
    // The PC's counter is behind the phone's: it lost data, so the cursor follows it and everything is sent again.
    if (answer.reset) { reset = true; seq = answer.seq } else seq = Math.max(seq, answer.seq)
  }
  // Read again: the phone may have changed while the calls were in flight.
  const merged = applyRows(incoming, readPref(storage, TRACKED_KEY, tracked, parseTracked), readPref(storage, GONE_KEY, gone, parseGone), readPref(storage, READS_KEY, reads, parseReads), sites)
  const changed = incoming.length > 0
  if (changed) {
    const saved = [writePref(storage, TRACKED_KEY, merged.tracked), writePref(storage, GONE_KEY, capGone(merged.gone)), writePref(storage, READS_KEY, merged.reads)]
    // A failed write (storage full) must not move the cursor past rows the phone never kept.
    if (saved.includes(false)) return false
  }
  writePref(storage, STATE_KEY, { seq, pushed: reset ? 0 : startedAt, sites: siteIds })
  return changed
}
