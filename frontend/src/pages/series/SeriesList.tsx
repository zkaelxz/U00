/** The Series folder list: streamers first once any series has one, then series, each opening its Series page. */
import { useMemo, useState } from 'react'

import { Breadcrumbs } from '../../nav/BreadcrumbNav'
import { coverThumbUrl } from '../../api/metadata'
import { listAllSeries } from '../../api/series'
import { ButtonLink } from '../../components/Button'
import { Card } from '../../components/Card'
import { RetryBanner } from '../../components/RetryBanner'
import { EmptyState } from '../../components/EmptyState'
import { PageShell } from '../../components/PageShell'
import { useLoad } from '../../hooks/useLoad'
import { plural } from '../../labels'
import { routeHref } from '../../router'
import { LibrarySegment } from '../libraryNav/LibrarySegment'
import { filterSeries, filterStreamers, seriesOfStreamer, streamerFolders } from './seriesModel'
import './seriesPage.css'

// streamer: one streamer's series ("" for the series with none); undefined: the top level.
export default function SeriesListPage({ streamer }: { streamer?: string }) {
  const [query, setQuery] = useState('')
  const [reloads, setReloads] = useState(0)
  const all = useLoad(listAllSeries, reloads)
  const items = useMemo(() => all.data?.items ?? [], [all.data])
  const byStreamer = streamer === undefined && items.some((s) => s.streamer)
  const inFolder = useMemo(() => (streamer === undefined ? items : seriesOfStreamer(items, streamer)), [items, streamer])
  const folders = useMemo(() => (byStreamer ? filterStreamers(streamerFolders(items), query) : []), [byStreamer, items, query])
  const shown = useMemo(() => filterSeries(inFolder, query), [inFolder, query])
  const total = byStreamer ? streamerFolders(items).length : inFolder.length
  const here = streamer === undefined ? (byStreamer ? 'Streamers' : 'Series') : (streamer || 'No streamer')

  return (
    <PageShell
      width="standard"
      className="series-list-page"
      title={here}
      back={streamer === undefined ? <LibrarySegment current="series" /> : <Breadcrumbs crumbs={[
        { label: 'Library', href: routeHref({ name: 'library' }) },
        { label: 'Streamers', href: routeHref({ name: 'series-list' }) },
        { label: here },
      ]} />}
      meta={all.data && (byStreamer ? plural(total, 'streamer') : total === 1 ? '1 series' : `${total} series`)}
    >
      <RetryBanner error={all.error} onRetry={() => setReloads((n) => n + 1)} />
      {streamer === undefined && all.data && total === 0 && (
        <Card>
          <EmptyState variant="first-run" action={<ButtonLink href={routeHref({ name: 'library' })}>Go to Library</ButtonLink>}>
            No series yet: add a title to a new series from its details.
          </EmptyState>
        </Card>
      )}
      {total > 6 && (
        <input
          type="search" aria-label={byStreamer ? 'Search streamers' : 'Search series'}
          placeholder={byStreamer ? 'Search streamers' : 'Search series'} value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      )}
      {byStreamer && (
        <Card>
          <ul className="series-folders" data-testid="streamer-folders">
            {folders.map((f) => (
              <li key={f.name ?? ''}>
                <a className="series-folder" href={routeHref({ name: 'series-list', streamer: f.name ?? '' })}>
                  <span className="series-folder-icon" aria-hidden="true">{f.name === null ? '📂' : '🎙️'}</span>
                  <span className="series-folder-name">{f.name ?? 'No streamer'}</span>
                  <span className="muted series-folder-count">
                    {f.name === null ? plural(f.titleCount, 'title') : `${plural(f.seriesCount, 'series', 'series')} · ${plural(f.titleCount, 'title')}`}
                  </span>
                </a>
              </li>
            ))}
          </ul>
          {folders.length === 0 && <EmptyState variant="filtered" onClear={() => setQuery('')}>No streamers match "{query}".</EmptyState>}
          <p className="muted">A streamer is a name you give a series in its Settings tab.</p>
        </Card>
      )}
      {!byStreamer && total > 0 && (
        <Card>
          <ul className="series-folders" data-testid="series-folders">
            {shown.map((s) => (
              <li key={s.id}>
                <a className="series-folder" href={routeHref({ name: 'series', id: s.id })}>
                  {s.cover_title_id ? (
                    <img className="series-folder-cover" src={coverThumbUrl(s.cover_title_id)} alt="" loading="lazy" />
                  ) : (
                    <span className="series-folder-icon" aria-hidden="true">📁</span>
                  )}
                  <span className="series-folder-name">{s.name}</span>
                  <span className="muted series-folder-count">{s.title_count === 1 ? '1 title' : `${s.title_count} titles`}</span>
                </a>
              </li>
            ))}
          </ul>
          {shown.length === 0 && <EmptyState variant="filtered" onClear={() => setQuery('')}>No series match "{query}".</EmptyState>}
        </Card>
      )}
      {streamer !== undefined && all.data && total === 0 && (
        <EmptyState variant="first-run" action={<ButtonLink href={routeHref({ name: 'series-list' })}>All series</ButtonLink>}>
          No series are filed under this streamer now.
        </EmptyState>
      )}
    </PageShell>
  )
}
