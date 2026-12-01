import { useState } from 'react'

import { startBrowse } from '../../api/sources'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { buttonClass } from '../../components/uiClasses'
import type { BrowseResult, OpenSeries, SourceSummary } from '../../types/sources'
import { openerKey } from './sourcesFormat'
import { SearchCover } from './SearchCover'
import { useAddToLibrary } from './useAddToLibrary'
import type { SourcesJob } from './useSourcesJob'

/**
 * "Browse a site": one page of a source's Popular or Latest list with covers, for the sites that have one.
 * A row opens the same series panel a search result does.
 */
export function BrowsePanel({ sources, job, onOpen }: {
  sources: SourceSummary[]
  job: SourcesJob<BrowseResult>
  onOpen: (s: OpenSeries, openerKey?: string) => void
}) {
  const browsable = sources.filter((s) => s.enabled && !s.extension_only && (s.supports.popular || s.supports.latest))
  const [picked, setPicked] = useState('')
  const library = useAddToLibrary(sources)
  if (browsable.length === 0) return null
  const source = browsable.find((s) => s.name === picked) ?? browsable[0]
  const running = job.status === 'running'
  const result = job.status === 'done' ? job.result : null
  const go = (kind: 'popular' | 'latest', page: number) => job.start(() => startBrowse(source.name, kind, page))
  const shownFor = result && result.source === source.name ? result : null

  return (
    <section className="sources-browse" aria-label="Browse a site">
      <h2>Browse a site</h2>
      <div className="sources-browse-pick">
        <Field label="Site">
          <select value={source.name} onChange={(e) => setPicked(e.target.value)} disabled={running}>
            {browsable.map((s) => <option key={s.name} value={s.name}>{s.display_name}</option>)}
          </select>
        </Field>
        {source.supports.popular && (
          <button type="button" className={buttonClass('secondary')} disabled={running} onClick={() => go('popular', 1)}>Popular</button>
        )}
        {source.supports.latest && (
          <button type="button" className={buttonClass('secondary')} disabled={running} onClick={() => go('latest', 1)}>Latest</button>
        )}
      </div>
      <ErrorBanner error={job.startError ?? job.error} onDismiss={job.clearStartError} describe={{ serverText: true }} />
      <ErrorBanner error={library.addError} onDismiss={library.clearAddError} />
      {running && <p className="muted" role="status">Loading the list…</p>}
      {shownFor && (
        <>
          <ul className="source-results" data-testid="browse-results">
            {shownFor.entries.map((e) => (
              <li key={e.series_id}>
                <SearchCover entry={e} />
                <span className="source-result-text"><strong>{e.title}</strong></span>
                <div className="actions">
                {library.action(e, e.title)}
                <button
                  type="button"
                  className={buttonClass('secondary', 'sm')}
                  data-opener={openerKey(e.source, e.series_id)}
                  onClick={() => onOpen({ source: e.source, series_id: e.series_id, title: e.title }, openerKey(e.source, e.series_id))}
                >
                  Open on {source.display_name}
                </button>
                </div>
              </li>
            ))}
          </ul>
          {shownFor.entries.length === 0 && <p className="muted">That is the end of the list.</p>}
          <div className="actions">
            {shownFor.page > 1 && (
              <button type="button" className={buttonClass('ghost', 'sm')} disabled={running} onClick={() => go(shownFor.list, shownFor.page - 1)}>Previous page</button>
            )}
            {shownFor.entries.length > 0 && (
              <button type="button" className={buttonClass('ghost', 'sm')} disabled={running} onClick={() => go(shownFor.list, shownFor.page + 1)}>Next page</button>
            )}
          </div>
        </>
      )}
    </section>
  )
}

