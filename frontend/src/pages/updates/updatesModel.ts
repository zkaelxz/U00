// What the Updates page lists: new chapters and followed channels that are live or scheduled, newest first.
// No React here, so the ordering and wording are unit-tested in updatesModel.test.ts.
import { followName } from '../../api/liveFollows'
import type { LiveFollow } from '../../types/live'
import type { OpenSeries, SourceNotification, TrackedSeries } from '../../types/sources'

export type SourceKind = 'comics' | 'novels' | 'media'

export type UpdateItem =
  | { kind: 'chapter'; key: string; at: number; title: string; count: number; sourceName: string; series: OpenSeries; ids: number[]; sourceKind: SourceKind; firstChapterId: string }
  | { kind: 'live'; key: string; at: number; title: string; state: 'live' | 'upcoming'; detail: string; startsAt: number | null }

/** Same wording as the Live page's followed-channels row, minus the bits that need a clock. */
function liveDetail(f: Pick<LiveFollow, 'state' | 'stream_title'>): string {
  const title = f.stream_title.trim()
  if (f.state === 'live') return title ? `Live now: ${title}` : 'Live now'
  return title ? `Scheduled: ${title}` : 'Scheduled stream'
}

/**
 * `follows` may hold other people's channels (the PC owner is shown everyone's on the Live page); an Updates
 * page is about what is new for the viewer, so only their own count here.
 * Several unseen chapters of one series fold into one row, so a long series can't push every channel off the page.
 */
export function buildUpdates(
  notifications: SourceNotification[],
  tracked: TrackedSeries[],
  follows: LiveFollow[],
  display: (source: string) => string,
  kindOf: (source: string) => SourceKind = () => 'comics',
): UpdateItem[] {
  const items: UpdateItem[] = []
  const bySeries = new Map<string, { n: SourceNotification; first: SourceNotification; count: number; ids: number[] }>()
  for (const n of notifications) {
    if (n.dismissed) continue
    const key = `${n.source}:${n.series_id}`
    const seen = bySeries.get(key)
    if (!seen) bySeries.set(key, { n, first: n, count: 1, ids: [n.id] })
    else {
      seen.count += 1
      seen.ids.push(n.id)
      if (n.created_at > seen.n.created_at) seen.n = n
      if (n.created_at < seen.first.created_at) seen.first = n
    }
  }
  for (const [key, { n, first, count, ids }] of bySeries) {
    const title = n.title || tracked.find((t) => t.source === n.source && t.series_id === n.series_id)?.title || n.series_id
    items.push({
      kind: 'chapter',
      key: `chapter:${key}`,
      at: n.created_at,
      title,
      count,
      sourceName: display(n.source),
      series: { source: n.source, series_id: n.series_id, title },
      ids,
      sourceKind: kindOf(n.source),
      // Read starts at the oldest unseen chapter, so a run of new ones is read in order.
      firstChapterId: first.chapter_id,
    })
  }
  for (const f of follows) {
    if (!f.mine || (f.state !== 'live' && f.state !== 'upcoming')) continue
    items.push({
      kind: 'live',
      key: `live:${f.id}`,
      at: f.last_checked_at ?? f.created_at,
      title: followName(f),
      state: f.state,
      detail: liveDetail(f),
      startsAt: f.starts_at ?? null,
    })
  }
  return items.sort((a, b) => b.at - a.at || a.key.localeCompare(b.key))
}

/** A tracked series with nothing new: it is listed under Up to date, after the new ones. */
export interface UpToDateRow { kind: 'tracked'; key: string; title: string; sourceName: string; series: TrackedSeries; sourceKind: SourceKind }

/** Every tracked series without a row of new chapters in `items`, in the order they were tracked. */
export function upToDateRows(
  tracked: TrackedSeries[],
  items: UpdateItem[],
  display: (source: string) => string,
  kindOf: (source: string) => SourceKind = () => 'comics',
): UpToDateRow[] {
  const withNew = new Set(items.map((i) => i.key))
  return tracked
    .filter((t) => !withNew.has(`chapter:${t.source}:${t.series_id}`))
    .map((t) => ({ kind: 'tracked' as const, key: `${t.source}:${t.series_id}`, title: t.title || t.series_id, sourceName: display(t.source), series: t, sourceKind: kindOf(t.source) }))
}

/** " · 2 with new chapters", said after the tracked count; empty when nothing is new. */
export function withNewText(items: UpdateItem[]): string {
  const n = items.filter((i) => i.kind === 'chapter').length
  return n > 0 ? ` · ${n} with new chapters` : ''
}

export type UpdateFilter = 'all' | 'comics' | 'novels' | 'channels'

export const UPDATE_FILTERS: { id: UpdateFilter; label: string }[] = [
  { id: 'all', label: 'All' },
  { id: 'comics', label: 'Comics' },
  { id: 'novels', label: 'Novels' },
  { id: 'channels', label: 'Channels' },
]

/** Channels are the live rows; a chapter or series of audio or video shows under All only. */
export function filterUpdates<T extends UpdateItem | UpToDateRow>(items: T[], filter: UpdateFilter): T[] {
  if (filter === 'all') return items
  if (filter === 'channels') return items.filter((i) => i.kind === 'live')
  return items.filter((i) => {
    const row: UpdateItem | UpToDateRow = i
    return row.kind !== 'live' && row.sourceKind === filter
  })
}

/** Day heading by the viewer's local calendar: Today, Yesterday, This week (the last six days), then Earlier. */
export function dayHeading(at: number, nowMs = Date.now()): string {
  const startOfDay = (ms: number) => { const d = new Date(ms); d.setHours(0, 0, 0, 0); return d.getTime() }
  const days = Math.round((startOfDay(nowMs) - startOfDay(at * 1000)) / 86_400_000)
  if (days <= 0) return 'Today'
  if (days === 1) return 'Yesterday'
  return days < 7 ? 'This week' : 'Earlier'
}

/** Consecutive rows under one heading; the list is already newest first. */
export function groupByDay(items: readonly UpdateItem[], nowMs = Date.now()): { heading: string; items: UpdateItem[] }[] {
  const out: { heading: string; items: UpdateItem[] }[] = []
  for (const item of items) {
    const heading = dayHeading(item.at, nowMs)
    const last = out[out.length - 1]
    if (last?.heading === heading) last.items.push(item)
    else out.push({ heading, items: [item] })
  }
  return out
}
