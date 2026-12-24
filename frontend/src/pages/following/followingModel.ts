// Tracked series: which group each one belongs to, and what its card and its options say. No React here, so it is unit-tested.
import { pluralLocale } from '../../labels'
import type { SourceNotification, SourceSummary, TrackedSeries } from '../../types/sources'
import { ago, until } from '../sources/sourcesFormat'
import type { LastRead, ReadChapter } from '../sources/sourceReadLogic'

/** A site whose series are only in English is read in place, so following one keeps no title in the Library. */
export const isEnglishSource = (source: SourceSummary | undefined): boolean =>
  !!source && source.languages.length > 0 && source.languages.every((l) => l === 'en')

export const seriesKey = (s: { source: string; series_id: string }) => `${s.source}:${s.series_id}`

export interface FollowingRow {
  key: string
  title: string
  unread: number
  /** Position among the followed series, oldest first. */
  order: number
  series: TrackedSeries
}

/** The PC's tracked series, those linked to a Library title apart from those only read online. */
export function followingRows(tracked: TrackedSeries[], notes: SourceNotification[]): { linked: FollowingRow[]; online: FollowingRow[] } {
  const unread = new Map<string, number>()
  for (const n of notes) if (!n.dismissed) unread.set(seriesKey(n), (unread.get(seriesKey(n)) ?? 0) + 1)
  const rows = tracked.map((series, order) => ({ key: seriesKey(series), title: series.title || series.series_id, unread: unread.get(seriesKey(series)) ?? 0, order, series }))
  return { linked: rows.filter((r) => r.series.drama_id != null), online: rows.filter((r) => r.series.drama_id == null) }
}

const TROUBLE: Record<NonNullable<TrackedSeries['site_trouble']>, string> = {
  removed: 'Site no longer supported',
  silent: 'Site not answering',
  unreadable: "Last check couldn't read it",
}

/**
 * A card's status line. `autoImport` is the global Auto-import switch, or null where this viewer can't read it; a series'
 * own choice wins over it, as in a check (services/chapter_check_service.py). A site in trouble comes first: nothing is
 * downloaded from it, whatever the switches say.
 */
export function followStatus(t: TrackedSeries, autoImport: boolean | null): { text: string; warn: boolean } {
  if (t.site_trouble) return { text: TROUBLE[t.site_trouble], warn: true }
  const failing = failingSaves(t)
  if (failing) return { text: failing, warn: true }
  if (t.drama_id == null) return { text: t.save_cbz ? 'Not in your Library · Saves CBZ' : 'Not in your Library', warn: false }
  const on = t.auto_import ?? autoImport
  return { text: on === null ? 'Linked to a title' : on ? 'Downloads new chapters' : 'Not downloading', warn: false }
}

/** "2 chapters keep failing to save as CBZ", or null. Only the account the series is saved for is told. */
export function failingSaves(t: TrackedSeries): string | null {
  const n = t.failing_saves?.length ?? 0
  return n === 0 ? null : `${pluralLocale(n, 'chapter')} ${n === 1 ? 'keeps' : 'keep'} failing to save as CBZ`
}

/** When a series was last looked at and when it is next. */
export function checkLine(t: TrackedSeries, nowMs = Date.now()): string {
  const last = t.extension_only ? 'Extension only: skipped'
    : t.last_check_error ? `Last check failed: ${t.last_check_error}`
      : t.last_checked ? `Checked ${ago(t.last_checked, nowMs)}` : 'Not checked yet'
  return t.next_check_at ? `${last.replace(/\.$/, '')} · next check ${until(t.next_check_at, nowMs)}` : last
}

/** "12 series · 3 with new chapters"; `withNew` is null while the counts are unknown. */
export const followMeta = (total: number, withNew: number | null): string =>
  withNew === null ? `${total} series` : `${total} series · ${withNew} with new chapters`

/** "Chapter 12 · page 4". */
export const placeLabel = (last: LastRead, list: ReadChapter[]): string =>
  `${list.find((c) => c.id === last.chapter)?.title || last.chapter} · page ${last.page}`

export const cardId = (key: string) => `follow-${key}`

/** The card that takes the focus once `gone` has left the page: the next one, else the one before it. */
export function cardAfter(keys: string[], gone: string): string | null {
  const at = keys.indexOf(gone)
  return at < 0 ? null : keys[at + 1] ?? keys[at - 1] ?? null
}
