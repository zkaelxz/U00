import { Fragment, useEffect, useState } from 'react'

import { createDrama } from '../../api/library'
import { searchCoverUrl, setTrackedAutoImport, startSearch } from '../../api/sources'
import { trackSeries } from '../../api/sourcesImport'
import { ButtonLink } from '../../components/Button'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { Section } from '../../components/Section'
import { Toggle } from '../../components/Toggle'
import { buttonClass } from '../../components/uiClasses'
import { useHolds } from '../../hooks/useHolds'
import { usePersistedState } from '../../hooks/usePersistedState'
import { useReadiness } from '../../hooks/useReadiness'
import { routeHref } from '../../router'
import { browserTierNeed } from '../readiness/needs'
import { newDramaRequest } from './urlImportFormat'
import { NeedsInstall } from '../readiness/NeedsInstall'
import type { OpenSeries, SearchResult, SourceSummary } from '../../types/sources'
import { RESULTS_PAGE, kindOf, browserHeldSources, describeSourceError, excludedAfterBulkPick, groupSourcesByKindAndLanguage, sourceProgressPercent, resultsHeader, searchDisabledReason, searchInSummary, searchSourcesParam, searchableSources, selectedSources } from './sourcesFormat'
import type { SourceErrorCopy } from './sourcesFormat'
import { openerKey } from './sourcesFormat'
import type { SourcesJob } from './useSourcesJob'
import { WebSearchFallback } from './WebSearchFallback'

/** One failed source call: the copy, a browser-check link and Try again. */
export function SourceErrorLine({ copy, onRetry }: { copy: SourceErrorCopy; onRetry?: () => void }) {
  return (
    <p className="warn source-error" role="alert">
      {copy.text}
      {copy.openUrl && (
        <>
          {' '}
          <a href={copy.openUrl} target="_blank" rel="noopener noreferrer">
            Open page ↗
          </a>
        </>
      )}
      {copy.retry && onRetry && (
        <>
          {' '}
          <button type="button" className={buttonClass('ghost', 'sm')} onClick={onRetry}>
            Try again
          </button>
        </>
      )}
    </p>
  )
}

type Props = {
  sources: SourceSummary[]
  remote: boolean
  job: SourcesJob<SearchResult>
  // Phone/tablet: an open series replaces the results (kept mounted, so
  // "Show more" and the scroll position survive).
  resultsHidden: boolean
  onOpen: (series: OpenSeries, opener: string) => void
  // Web-search fallback: puts a result's address into the Paste a link box
  // (null where that box is not available).
  onUseLink: ((url: string) => void) | null
  // A source picked from the Sources list: search just that one (n: a new pick each time).
  only?: { name: string; n: number } | null
  // A name Find & Add typed: fills the box and runs the search once.
  handoff?: string | null
}

function SearchCover({ entry }: { entry: SearchResult['results'][number]['entries'][number] | undefined }) {
  const [broken, setBroken] = useState(false)
  if (!entry || broken) return null
  return <img className="source-cover" src={searchCoverUrl(entry.source, entry.series_id)} alt="" loading="lazy" decoding="async" onError={() => setBroken(true)} />
}

export function SearchPanel({ sources, remote, job, resultsHidden, onOpen, onUseLink, only = null, handoff = null }: Props) {
  const [query, setQuery] = useState('')
  // Unticked source names; everything else searchable is ticked.
  const [excluded, setExcluded] = usePersistedState<string[]>('sources.searchIn', [])
  const [shown, setShown] = useState(RESULTS_PAGE)
  const { readiness } = useReadiness()
  const browserNeed = browserTierNeed(readiness)
  const searchable = searchableSources(sources, !!browserNeed)
  const held = browserHeldSources(sources, !!browserNeed)
  const names = searchable.map((s) => s.name)
  // Kept apart from the saved ticks, so a one-off pick from the list doesn't overwrite the person's choice.
  const [onlyName, setOnlyName] = useState<string | null>(only?.name ?? null)
  const [seenOnly, setSeenOnly] = useState(only?.n ?? 0)
  if ((only?.n ?? 0) !== seenOnly) {
    setSeenOnly(only?.n ?? 0)
    setOnlyName(only?.name ?? null)
  }
  const onlyActive = onlyName !== null && names.includes(onlyName) ? onlyName : null
  const selected = onlyActive ? [onlyActive] : selectedSources(names, Array.isArray(excluded) ? excluded : [])
  const running = job.status === 'running'
  const reason = searchDisabledReason(query, names.length, selected.length, remote)
  const display = (name: string) => sources.find((s) => s.name === name)?.display_name ?? name
  // One tap makes the comic or novel title with its source link; audio and video series open in the list instead.
  const canCreate = useHolds('library.create')
  const [added, setAdded] = useState<Record<string, number>>({})
  const [adding, setAdding] = useState<string | null>(null)
  const [addError, setAddError] = useState<unknown>(null)
  // Adding a result also follows it with Download new chapters on, so one press is the whole of "add to library".
  // The title shows at once; following reads the site's chapter list, which is slow, and may fail on its own.
  const [following, setFollowing] = useState<Record<string, 'pending' | 'done' | 'failed'>>({})
  function follow(key: string, entry: { source: string; series_id: string }, dramaId: number) {
    setFollowing((cur) => ({ ...cur, [key]: 'pending' }))
    const finish = (state: 'done' | 'failed') => setFollowing((cur) => ({ ...cur, [key]: state }))
    trackSeries(entry.source, entry.series_id, dramaId)
      .then(() => setTrackedAutoImport(entry.source, entry.series_id, true))
      .then(() => finish('done'), () => finish('failed'))
  }
  function addToLibrary(key: string, entry: { source: string; series_id: string; url: string }, title: string) {
    const src = sources.find((x) => x.name === entry.source)
    if (!src) return
    setAdding(key)
    setAddError(null)
    createDrama({ ...newDramaRequest(title, src.languages[0] ?? null, kindOf(src) === 'comics'), source_url: entry.url, translate_title: true }).then(
      (d) => {
        setAdding(null)
        setAdded((cur) => ({ ...cur, [key]: d.id }))
        follow(key, entry, d.id)
      },
      (e: unknown) => { setAdding(null); setAddError(e) },
    )
  }

  function toggleSource(name: string, on: boolean) {
    const next = on ? selected.filter((n) => n !== name).concat(name) : selected.filter((n) => n !== name)
    // Remember only currently searchable names, so stale ones drop out.
    setExcluded(names.filter((n) => !next.includes(n)))
  }

  useEffect(() => {
    if (!handoff) return
    setQuery(handoff)
    if (names.length === 0 || selected.length === 0) return
    setShown(RESULTS_PAGE)
    job.start(() => startSearch(handoff, searchSourcesParam(names, selected)))
    // A new name is the only trigger; the source lists have settled by the time this panel renders.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [handoff])

  function submit(e: React.FormEvent) {
    e.preventDefault()
    if (reason || running) return
    setShown(RESULTS_PAGE)
    const q = query.trim()
    const param = searchSourcesParam(names, selected)
    job.start(() => startSearch(q, param))
  }

  const result = job.status === 'done' ? job.result : null
  const errors = result ? Object.entries(result.errors ?? {}) : []

  return (
    <>
      <form role="search" className="sources-search" onSubmit={submit} aria-label="Search sources">
        <div className="sources-search-row">
          <input
            type="search"
            enterKeyHint="search"
            inputMode="search"
            maxLength={200}
            autoComplete="off"
            aria-label="Title"
            placeholder="Title"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <button type="submit" className={buttonClass('primary')} disabled={!!reason || running}>
            Search
          </button>
        </div>
        {onlyActive !== null && (
          <p className="muted sources-only">
            Searching only {display(onlyActive)}.{' '}
            <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => setOnlyName(null)}>
              Search all sources
            </button>
          </p>
        )}
        {reason && <p className="muted sources-reason">{reason}</p>}
        {browserNeed && held.length > 0 && <NeedsInstall need={browserNeed} />}
        {names.length > 0 && (
          <Section
            title="Search in"
            defaultOpen
            storageKey="sources.searchIn"
            summary={searchInSummary(selected.length, names.length)}
          >
            <p className="sources-search-in-pick">
              <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => setExcluded(excludedAfterBulkPick(names, 'all'))}>
                All
              </button>
              <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => setExcluded(excludedAfterBulkPick(names, 'none'))}>
                None
              </button>
            </p>
            {groupSourcesByKindAndLanguage(searchable).map((kind) => (
              <div key={kind.kind} className="sources-search-lang">
                <h2>{kind.label}</h2>
                {kind.languages.map((lang) => (
                  <div key={lang.language} className="sources-search-kind">
                    <p className="muted">{lang.label}</p>
                    <div className="setting-list toggle-grid sources-search-in">
                      {lang.sources.map((s) => (
                        <Field key={s.name} label={s.display_name}>
                          <Toggle checked={selected.includes(s.name)} onChange={(on) => toggleSource(s.name, on)} />
                        </Field>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            ))}
          </Section>
        )}
      </form>

      <ErrorBanner error={job.startError} onDismiss={job.clearStartError} describe={{ serverText: true }} />

      <div aria-live="polite" className="sources-running">
        {running && (
          <p>
            Searching…{sourceProgressPercent(job.progress)} ·{' '}
            <button type="button" className={buttonClass('ghost', 'sm')} onClick={job.cancel}>
              Cancel
            </button>
          </p>
        )}
      </div>
      {running && <p className="muted">Each source is paced, so this can take a minute.</p>}

      {job.status === 'error' && job.error && (
        <SourceErrorLine copy={describeSourceError(job.error, 'The search', remote)} />
      )}

      {result && (
        <div className="sources-results" hidden={resultsHidden} data-testid="search-results">
          <div className="list-head">
            <p>
              <strong>{resultsHeader(result.results.length, errors.length)}</strong>
            </p>
            <button type="button" className={buttonClass('ghost', 'sm')} onClick={job.reset}>
              Clear
            </button>
          </div>
          {result.cancelled && <p className="muted">Stopped. Showing what came back before you cancelled.</p>}
          {!result.results.length && <p className="muted">No results for "{result.query}".</p>}
          {!result.results.length && !result.cancelled && (
            <WebSearchFallback key={result.query} query={result.query} onUseLink={onUseLink} />
          )}
          {errors.map(([name, err]) => (
            <SourceErrorLine
              key={name}
              copy={describeSourceError(err, display(name), remote)}
              onRetry={() => job.start(() => startSearch(result.query, searchSourcesParam(names, selected)))}
            />
          ))}
          <ErrorBanner error={addError} onDismiss={() => setAddError(null)} />
          {result.results.length > 0 && (
            <ul className="source-results">
              {result.results.slice(0, shown).map((m) => (
                <li key={m.key}>
                  <SearchCover entry={m.entries.find((e) => e.cover_url)} />
                  <span className="source-result-text">
                    <strong>{m.title}</strong>
                    <span className="muted">on {m.sources.map(display).join(' · ')}</span>
                  </span>
                  <div className="actions">
                    {m.entries.map((e) => {
                      const key = `${e.source}:${e.series_id}`
                      const src = sources.find((x) => x.name === e.source)
                      return (
                      <Fragment key={key}>
                      {added[key] != null ? (
                        <>
                          <ButtonLink size="sm" variant="secondary" href={routeHref({ name: 'drama', id: added[key], stage: null })}>In your Library: Open</ButtonLink>
                          {following[key] === 'pending' && <span className="muted" role="status">Following for new chapters…</span>}
                          {following[key] === 'done' && <span className="muted">Following</span>}
                          {following[key] === 'failed' && (
                            <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => follow(key, e, added[key])}>
                              Follow for new chapters
                            </button>
                          )}
                        </>
                      ) : canCreate && src && kindOf(src) !== 'media' && e.url ? (
                        <button type="button" className={buttonClass('primary', 'sm')} disabled={adding !== null} onClick={() => addToLibrary(key, e, e.title || m.title)}>
                          {adding === key ? 'Adding…' : 'Add to Library'}
                        </button>
                      ) : null}
                      <button
                        key={`${e.source}:${e.series_id}`}
                        type="button"
                        className={buttonClass('secondary', 'sm')}
                        data-opener={openerKey(e.source, e.series_id)}
                        onClick={() =>
                          onOpen({ source: e.source, series_id: e.series_id, title: e.title || m.title },
                            openerKey(e.source, e.series_id))
                        }
                      >
                        Open on {display(e.source)}
                      </button>
                      </Fragment>
                      )
                    })}
                  </div>
                </li>
              ))}
            </ul>
          )}
          {result.results.length > shown && (
            <button type="button" className={buttonClass('secondary')} onClick={() => setShown((n) => n + RESULTS_PAGE)}>
              Show {Math.min(RESULTS_PAGE, result.results.length - shown)} more
            </button>
          )}
        </div>
      )}
    </>
  )
}
