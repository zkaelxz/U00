// Pure helpers for the header bell (components/NotificationBell.tsx):
// what counts as unread, the "last seen" mark in localStorage, labels and
// short times. Unit-tested in notificationBell.test.ts.
import type { NotificationItem, NotificationKind, NotificationTarget } from '../types/notifications'
import type { BadgeTone } from './labels'
import { browserStorage } from '../hooks/usePersistedState'
import { routeHref } from '../router'

export const LAST_SEEN_KEY = 'baihe.notifications.lastSeen'
export const POLL_MS = 60_000

// The newest item the user has seen: its id and time. The server's ids
// start again at 1 when it restarts (the list is in memory only), so an
// item also counts as new when it is newer than the last seen time.
type Seen = { id: number; at: number }

export const NOTHING_SEEN: Seen = { id: 0, at: 0 }

export function readSeen(store: Storage | null = browserStorage()): Seen {
  try {
    const raw = store?.getItem(LAST_SEEN_KEY)
    if (!raw) return NOTHING_SEEN
    const v = JSON.parse(raw) as Partial<Seen> | null
    const id = typeof v?.id === 'number' && Number.isFinite(v.id) ? v.id : 0
    const at = typeof v?.at === 'number' && Number.isFinite(v.at) ? v.at : 0
    return { id, at }
  } catch {
    return NOTHING_SEEN
  }
}

export function writeSeen(seen: Seen, store: Storage | null = browserStorage()): void {
  try {
    store?.setItem(LAST_SEEN_KEY, JSON.stringify(seen))
  } catch {
    // Storage blocked or full: the count just comes back after a reload.
  }
}

export function isUnread(item: NotificationItem, seen: Seen): boolean {
  return item.id > seen.id || item.at > seen.at
}

export function unreadCount(items: NotificationItem[], seen: Seen): number {
  return items.filter((i) => isUnread(i, seen)).length
}

/** The mark after seeing `items`: their newest id and time (unchanged when empty). */
export function seenAfter(items: NotificationItem[], prev: Seen): Seen {
  if (items.length === 0) return prev
  return {
    id: Math.max(...items.map((i) => i.id)),
    at: Math.max(...items.map((i) => i.at)),
  }
}

// No brackets round the count: label-in-name matching ignores bracketed text, so the visible number would not be in the name.
export function bellLabel(unread: number): string {
  return unread > 0 ? `Alerts, ${unread} new` : 'Alerts'
}

const KIND_BADGE: Record<NotificationKind, { tone: BadgeTone; label: string }> = {
  job_done: { tone: 'ok', label: 'Done' },
  job_failed: { tone: 'bad', label: 'Failed' },
  chapters: { tone: 'info', label: 'New chapters' },
  remote: { tone: 'warn', label: 'Remote access' },
  resource: { tone: 'warn', label: 'This PC' },
  live: { tone: 'accent', label: 'Live' },
  waiting: { tone: 'warn', label: 'Waiting' },
  device_token: { tone: 'warn', label: 'Key ending' },
}

const isId = (v: unknown): v is number => typeof v === 'number' && Number.isInteger(v) && v > 0

/** A waiting entry's Open link and its tooltip, or null for no target or one this page does not know. */
export function targetLink(target: NotificationTarget | null | undefined): { href: string; title: string } | null {
  if (!target) return null
  if (target.page === 'glossary' && isId(target.drama_id))
    return { href: routeHref({ name: 'drama', id: target.drama_id, stage: 'translate', tab: 'glossary' }), title: 'Open the Glossary tab of this title' }
  if (target.page === 'review' && isId(target.drama_id))
    return { href: routeHref({ name: 'drama', id: target.drama_id, stage: 'review' }), title: 'Open the Review step of this title' }
  if (target.page === 'series' && isId(target.series_id))
    return { href: routeHref({ name: 'series', id: target.series_id }), title: 'Open the series page' }
  if (target.page === 'watch' && isId(target.drama_id)) return { href: routeHref({ name: 'watch', id: target.drama_id }), title: 'Open this title on the Watch page' }
  if (target.page === 'title' && isId(target.drama_id)) return { href: routeHref({ name: 'drama', id: target.drama_id, stage: null }), title: 'Open this title' }
  if (target.page === 'live' && isId(target.follow_id))
    return { href: routeHref({ name: 'live', follow: target.follow_id }), title: 'Open Live with this channel picked' }
  if (target.page === 'jobs') return { href: routeHref({ name: 'jobs' }), title: 'Open the Jobs page' }
  if (target.page === 'storage') return { href: routeHref({ name: 'library-tools', tab: 'storage' }), title: 'Open Storage in Library tools' }
  return null
}

/** Where an entry with no target opens: the same pages as the phone app's alerts (AlertFeed.pageOfKind). */
export function kindLink(kind: string): { href: string; title: string } | null {
  if (kind === 'job_failed' || kind === 'job_done' || kind === 'waiting') return { href: routeHref({ name: 'jobs' }), title: 'Open the Jobs page' }
  if (kind === 'chapters') return { href: routeHref({ name: 'updates' }), title: 'Open Updates' }
  if (kind === 'live') return { href: routeHref({ name: 'live' }), title: 'Open Live' }
  if (kind === 'device_token') return { href: routeHref({ name: 'settings', card: 'extension-devices' }), title: 'Open Extension and Grab devices in Settings' }
  return null
}

/** A row's button: the place its entry names, else that job's own details, else the page for its kind. */
export function rowLink(item: NotificationItem): { href: string; title: string; label: string } | null {
  const named = item.target && (item.kind === 'waiting' || item.kind === 'job_done' || item.kind === 'live')
  if (!named && item.job_id) return { href: routeHref({ name: 'jobs', job: item.job_id }), title: 'Open this job on the Jobs page', label: 'See details' }
  const open = named ? targetLink(item.target) : kindLink(item.kind)
  return open && { ...open, label: 'Open' }
}

/** "Starts at 14:05" in this browser's time, or null without a start time. */
export function startsAtText(startsAt: number | null | undefined): string | null {
  if (typeof startsAt !== 'number' || !Number.isFinite(startsAt)) return null
  return `Starts at ${new Date(startsAt * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })}`
}

/** What "Run them again" did, in one sentence. */
export function retriedText(r: { retried: number; skipped_paid: number; skipped_stale: number; started: boolean }): string {
  const plural = (n: number) => (n === 1 ? '1 item' : `${n} items`)
  const parts = [r.retried === 0 ? 'Nothing was put back in the queue.' : `${plural(r.retried)} put back in the queue${r.started ? ', and the queue started.' : '. Start the queue on the Jobs page.'}`]
  if (r.skipped_paid > 0) parts.push(r.skipped_paid === 1
    ? "1 item left as it was: it may use a paid engine your account can't use."
    : `${r.skipped_paid} items left as they were: they may use a paid engine your account can't use.`)
  if (r.skipped_stale > 0) parts.push(r.skipped_stale === 1
    ? '1 item left as it was: its saved settings no longer apply. Press Retry on it in the queue to see why.'
    : `${r.skipped_stale} items left as they were: their saved settings no longer apply. Press Retry on them in the queue to see why.`)
  return parts.join(' ')
}

export function kindBadge(kind: string): { tone: BadgeTone; label: string } {
  return KIND_BADGE[kind as NotificationKind] ?? { tone: 'neutral', label: 'Update' }
}

/** "just now", "5 min ago", "3 h ago", "2 d ago", then a short date. */
export function shortAgo(at: number, nowSec: number = Date.now() / 1000): string {
  const s = Math.max(0, nowSec - at)
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  if (s < 86_400) return `${Math.floor(s / 3600)} h ago`
  if (s < 7 * 86_400) return `${Math.floor(s / 86_400)} d ago`
  return new Date(at * 1000).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })
}

/** An ISO time for <time dateTime>, or undefined for a bad value. */
export function isoTime(at: number): string | undefined {
  const d = new Date(at * 1000)
  return Number.isFinite(d.getTime()) ? d.toISOString() : undefined
}

/** The panel's line when it lists nothing. It says "nothing new" only once a list has arrived. */
export function noRowsText(loaded: boolean, failed: boolean): string {
  if (loaded) return 'Nothing new. Finished, failed and waiting jobs show up here.'
  return failed ? 'Could not load alerts.' : 'Loading…'
}

export const KEPT_NOTE = 'Cleared when Baihe restarts. Jobs keeps the record.'
