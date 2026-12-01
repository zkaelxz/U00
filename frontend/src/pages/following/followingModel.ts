// Which followed series belong on the Following shelf, and how one row reads.
import type { SourceNotification, SourceSummary, TrackedSeries } from '../../types/sources'
import type { LastRead, ReadChapter } from '../sources/sourceReadLogic'

/** A site whose series are only in English is read in place, so following one keeps no title in the Library. */
export const isEnglishSource = (source: SourceSummary | undefined): boolean =>
  !!source && source.languages.length > 0 && source.languages.every((l) => l === 'en')

export interface FollowingRow {
  key: string
  source: string
  series_id: string
  title: string
  unread: number
  /** Position among the followed series, oldest first. */
  order: number
}

/**
 * Followed series with no linked title, on a site that is English: the ones hearted to read, not to translate.
 * Newest unread first, then by title, so what has something new sits at the top.
 */
export function followingRows(tracked: TrackedSeries[], notes: SourceNotification[], sources: SourceSummary[]): FollowingRow[] {
  const unread = new Map<string, number>()
  for (const n of notes) if (!n.dismissed) unread.set(`${n.source}:${n.series_id}`, (unread.get(`${n.source}:${n.series_id}`) ?? 0) + 1)
  return tracked
    .filter((t) => t.drama_id == null && isEnglishSource(sources.find((s) => s.name === t.source)))
    .map((t, order) => ({ key: `${t.source}:${t.series_id}`, source: t.source, series_id: t.series_id, title: t.title || t.series_id, unread: unread.get(`${t.source}:${t.series_id}`) ?? 0, order }))
    .sort((a, b) => b.unread - a.unread || a.title.localeCompare(b.title))
}

/** "Ch. 12 · page 4", or "Up to date"/"Not started" when there is no place to show. */
export function placeLabel(last: LastRead | null, list: ReadChapter[], unread: number): string {
  if (!last) return unread > 0 ? `${unread} new` : 'Not started'
  const chapter = list.find((c) => c.id === last.chapter)
  return `${chapter?.title || last.chapter} · page ${last.page}`
}
