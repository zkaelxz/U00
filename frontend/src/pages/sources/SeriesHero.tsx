import { PAGE_NAMES } from '../../nav/navItems'
import { buttonClass } from '../../components/uiClasses'
import type { OpenSeries, SourceSummary } from '../../types/sources'
import { browserStorage } from '../../hooks/usePersistedState'
import { SearchCover } from './SearchCover'
import { canReadInApp, loadLastRead, sourceReadHref } from './sourceReadLogic'
import { useAddToLibrary, type SeriesAbout } from './useAddToLibrary'

/**
 * The top of an open series: its cover and Add to library.
 */
export function SeriesHero({ open, title, siteUrl, sourceInfo, about }: {
  open: OpenSeries
  title: string
  siteUrl: string | null
  sourceInfo: SourceSummary | null | undefined
  about?: SeriesAbout
}) {
  const library = useAddToLibrary(sourceInfo ? [sourceInfo] : [])
  const entry = { source: open.source, series_id: open.series_id, url: siteUrl ?? '' }
  const st = library.stateOf(entry)
  const add = library.action(entry, title)
  return (
    <div className="series-hero">
      <SearchCover entry={{ ...entry, cover_url: '' }} />
      <div className="series-hero-actions">
        {add && (st.dramaId != null || st.followed ? add : (
          <button type="button" className={buttonClass('primary')} disabled={st.busy} onClick={() => library.add(entry, title, about)}>
            {st.adding ? 'Adding…' : st.target === PAGE_NAMES.tracked ? '♡ Track' : `♡ Add to ${st.target}`}
          </button>
        ))}
      </div>
    </div>
  )
}

/**
 * A floating play button at the bottom right, like Mihon's: Resume at this browser's place, or Start at the first chapter
 * (the sites the app reads in place list oldest first). It steps aside while chapters are ticked, so it never sits over the Import bar.
 */
export function ReadFab({ open, chapters, hidden }: {
  open: OpenSeries
  chapters: { chapter_id: string; title: string }[]
  hidden: boolean
}) {
  const first = chapters[0]
  if (hidden || !canReadInApp(open.source) || !first) return null
  // Only a place in a chapter this list still has counts, so a stale one falls back to Start.
  const last = loadLastRead(browserStorage(), open.source, open.series_id)
  const lastChapter = last ? chapters.find((c) => c.chapter_id === last.chapter) : undefined
  const resume = last && lastChapter
  const href = resume ? sourceReadHref(open.source, open.series_id, last.chapter, last.page) : sourceReadHref(open.source, open.series_id, first.chapter_id)
  const label = resume ? `Resume · ${lastChapter.title || lastChapter.chapter_id}, page ${last.page}` : 'Start reading'
  return (
    <a className="read-fab" href={href} aria-label={label}>
      <span aria-hidden="true">▶</span> {resume ? 'Resume' : 'Start'}
    </a>
  )
}
