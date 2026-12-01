import { ButtonLink } from '../../components/Button'
import { buttonClass } from '../../components/uiClasses'
import type { OpenSeries, SourceSummary } from '../../types/sources'
import { SearchCover } from './SearchCover'
import { sourceReadHref } from './sourceReadLogic'
import { useAddToLibrary } from './useAddToLibrary'

/**
 * The top of an open series: its cover with the two things a person comes to do, add it to the Library and start reading.
 * Start reading only shows for sites the app reads in place, and opens the first chapter of the list (those sites list oldest first).
 */
export function SeriesHero({ open, title, siteUrl, sourceInfo, firstChapter, readable }: {
  open: OpenSeries
  title: string
  siteUrl: string | null
  sourceInfo: SourceSummary | null | undefined
  firstChapter: string | null
  readable: boolean
}) {
  const library = useAddToLibrary(sourceInfo ? [sourceInfo] : [])
  const entry = { source: open.source, series_id: open.series_id, url: siteUrl ?? '' }
  const st = library.stateOf(entry)
  const add = library.action(entry, title)
  return (
    <div className="series-hero">
      <SearchCover entry={{ ...entry, cover_url: '' }} />
      <div className="series-hero-actions">
        {add && (st.dramaId != null ? add : (
          <button type="button" className={buttonClass('primary')} disabled={st.busy} onClick={() => library.add(entry, title)}>
            {st.adding ? 'Adding…' : '♡ Add to library'}
          </button>
        ))}
        {readable && firstChapter && (
          <ButtonLink href={sourceReadHref(open.source, open.series_id, firstChapter)}>Start reading</ButtonLink>
        )}
      </div>
    </div>
  )
}
