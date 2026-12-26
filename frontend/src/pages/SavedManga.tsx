/*
 * Saved manga (#/manga, #/manga/<source>/<series>): the chapters saved as
 * CBZ files (Sources "Save as CBZ", or a tracked series' auto-save), read in
 * the app. The list shows each series with a Continue link to where this
 * browser left off; a series shows its chapters. Library tools shows the
 * same list; the save folder lives in Settings.
 */
import { useCallback, useEffect, useState } from 'react'

import { Breadcrumbs } from '../nav/BreadcrumbNav'
import { PAGE_NAMES } from '../nav/navItems'
import { featureOn } from '../api/features'
import { listSavedChapters, listSavedSeries } from '../api/savedComics'
import { ButtonLink } from '../components/Button'
import { PageShell } from '../components/PageShell'
import { RetryBanner } from '../components/RetryBanner'
import { EmptyState } from '../components/EmptyState'
import type { SavedChapterList, SavedSeries } from '../types/savedComics'
import { chapterCount, loadLastRead, mangaReadHref, mangaSeriesHref, seriesTitle, type LastRead } from './manga/mangaLogic'
import { ago, isoTime } from './sources/sourcesFormat'
import './manga/manga.css'
import { useFeatures } from '../hooks/useFeatures'
import { usePcOnly } from '../hooks/usePcOnly'
import { browserStorage } from '../hooks/usePersistedState'
import { canImportSources, useSession } from '../hooks/useSession'
import { routeHref } from '../router'

const lastReadOf = (source: string, series: string) => loadLastRead(browserStorage(), source, series)

function continueHref(source: string, series: string, last: LastRead | null) {
  return last ? mangaReadHref(source, series, last.chapter, last.page) : null
}

function SeriesList() {
  const [items, setItems] = useState<SavedSeries[] | null>(null)
  const [error, setError] = useState<unknown>(null)
  const loadSeries = useCallback(() => listSavedSeries().then((s) => { setItems(s); setError(null) }, setError), [])
  useEffect(() => {
    void loadSeries()
  }, [loadSeries])
  return (
    <PageShell width="standard" className="manga-page" title="Saved manga" meta="Chapters saved as CBZ files, to read here or in any comic reader.">
      <RetryBanner error={error} onRetry={() => void loadSeries()} />
      {items === null ? (
        !error && <p className="muted">Loading…</p>
      ) : items.length === 0 ? (
        <EmptyState variant="first-run" testId="manga-empty" action={<ButtonLink href="#/sources">{PAGE_NAMES.online}</ButtonLink>}>
          No saved chapters yet: open a comic series and use Save as CBZ, or turn on “Save new chapters as CBZ” for a tracked one.
        </EmptyState>
      ) : (
        <SavedSeriesRows items={items} />
      )}
    </PageShell>
  )
}

// Also the "Saved manga" section of Library tools.
export function SavedSeriesRows({ items }: { items: SavedSeries[] }) {
  return (
    <ul className="manga-series scroll-box" tabIndex={0} aria-label="Saved series">
      {items.map((s) => {
        const last = lastReadOf(s.source, s.series)
        const resume = continueHref(s.source, s.series, last)
        return (
          <li key={`${s.source}/${s.series}`} className="card">
            <div>
              <a className="manga-series-title" href={mangaSeriesHref(s.source, s.series)}>{seriesTitle(s.series)}</a>
              <p className="muted">
                {s.source} · {chapterCount(s.chapter_count)}
                {s.updated_at !== null && (
                  <>
                    {' '}· last saved <time dateTime={isoTime(s.updated_at)}>{ago(s.updated_at)}</time>
                  </>
                )}
              </p>
            </div>
            <div className="actions">
              {resume && <ButtonLink size="sm" variant="primary" href={resume}>Continue</ButtonLink>}
              <ButtonLink size="sm" href={mangaSeriesHref(s.source, s.series)}>Chapters</ButtonLink>
            </div>
          </li>
        )
      })}
    </ul>
  )
}

function ChapterList({ source, series }: { source: string; series: string }) {
  const remote = usePcOnly() === 'remote'
  const session = useSession()
  const mayMove = featureOn('sources', useFeatures()) && (!remote || canImportSources(session))
  const [data, setData] = useState<SavedChapterList | null>(null)
  const [error, setError] = useState<unknown>(null)
  const load = useCallback(() => listSavedChapters(source, series).then((d) => { setData(d); setError(null) }, setError), [source, series])
  useEffect(() => {
    void load()
  }, [load])
  const last = lastReadOf(source, series)
  const resume = continueHref(source, series, last)
  return (
    <PageShell
      width="standard"
      className="manga-page"
      title={seriesTitle(series)}
      back={<Breadcrumbs crumbs={[{ label: 'Saved manga', href: '#/manga' }, { label: seriesTitle(series) }]} />}
      meta={(
        <p className="page-meta">
          {source}
          {data && ` · ${chapterCount(data.chapters.length)}`}
        </p>
      )}
      actions={(
        <>
          {resume ? (
            <ButtonLink variant="primary" href={resume}>Continue</ButtonLink>
          ) : (
            data?.chapters[0] && (
              <ButtonLink variant="primary" href={mangaReadHref(source, series, data.chapters[0].chapter)}>Start reading</ButtonLink>
            )
          )}
          {mayMove && !!data?.chapters.length && (
            <ButtonLink href={routeHref({ name: 'move-series', kind: 'saved', source, series_id: series })}>Continue from another site…</ButtonLink>
          )}
        </>
      )}
    >
      <RetryBanner error={error} onRetry={() => void load()} />
      {data === null ? (
        !error && <p className="muted">Loading…</p>
      ) : (
        <ol className="manga-chapters" aria-label="Chapters">
          {data.chapters.map((c) => (
            <li key={c.chapter}>
              <a href={mangaReadHref(source, series, c.chapter)}>{c.title}</a>
              {last?.chapter === c.chapter && <span className="muted"> · reading, page {last.page}</span>}
            </li>
          ))}
        </ol>
      )}
    </PageShell>
  )
}

export default function SavedMangaPage({ source, series }: { source?: string; series?: string }) {
  return source !== undefined && series !== undefined ? <ChapterList source={source} series={series} /> : <SeriesList />
}
