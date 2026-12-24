import { Fragment, useEffect, useRef, useState } from 'react'

import { startSearch } from '../../api/sources'
import { startUrlPreview, URL_PREVIEW_JOB_ID } from '../../api/sourcesImport'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { Section } from '../../components/Section'
import { Toggle } from '../../components/Toggle'
import { buttonClass } from '../../components/uiClasses'
import { useDeveloperMode } from '../../hooks/developerMode'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { usePersistedState } from '../../hooks/usePersistedState'
import { useReadiness } from '../../hooks/useReadiness'
import { routeHref } from '../../router'
import { browserTierNeed } from '../readiness/needs'
import { useAddToLibrary } from './useAddToLibrary'
import { SearchCover } from './SearchCover'
import { NeedsInstall } from '../readiness/NeedsInstall'
import type { OpenSeries, SearchResult, SourceSummary } from '../../types/sources'
import type { UrlPreview } from '../../types/sourcesImport'
import { RESULTS_PAGE, browserHeldSources, describeSourceError, excludedAfterBulkPick, groupSourcesByKindAndLanguage, looksLikeUrl, sourceProgressPercent, resultsHeader, searchAction, searchDisabledReason, searchInSummary, searchSourcesParam, searchableSources, selectedSources } from './sourcesFormat'
import type { SourceErrorCopy } from './sourcesFormat'
import { openerKey } from './sourcesFormat'
import { UrlBox } from './UrlBox'
import { MAX_URL_LEN } from './urlImportFormat'
import { useSourcesJob, type SourcesJob } from './useSourcesJob'
import { WebSearchFallback } from './WebSearchFallback'

// The server refuses a longer title.
const MAX_TITLE_LEN = 200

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
  // Null until they load: a link can be opened meanwhile, a title can't be searched.
  sources: SourceSummary[] | null
  remote: boolean
  // False without the right to import from a link.
  canLink: boolean
  job: SourcesJob<SearchResult>
  // Phone/tablet: an open series replaces the results (kept mounted, so
  // "Show more" and the scroll position survive).
  resultsHidden: boolean
  onOpen: (series: OpenSeries, opener: string) => void
  // A series opened from its link; the chapter is the one the link named.
  onOpenLinked: (series: OpenSeries, chapterId: string | null) => void
  // A source to search on its own, picked in its Browse list or on the Sites tab (a new object each pick).
  only?: { name: string } | null
  // A name the Add page typed: fills the box and runs the search once.
  handoff?: string | null
  // A link shared to the installed app: fills the box; the person still presses Open link.
  sharedUrl?: string
}

/** Browse's one box: a title searches the sites, a link opens its preview (UrlBox) under the box. */
export function SearchPanel({ sources: loaded, remote, canLink, job, resultsHidden, onOpen, onOpenLinked, only = null, handoff = null, sharedUrl }: Props) {
  const sources = loaded ?? []
  const ready = loaded !== null
  const [query, setQuery] = useState('')
  const box = useRef<HTMLInputElement>(null)
  const developerMode = useDeveloperMode()
  // Unticked source names; everything else searchable is ticked.
  const [excluded, setExcluded] = usePersistedState<string[]>('sources.searchIn', [])
  const [shown, setShown] = useState(RESULTS_PAGE)
  const { readiness } = useReadiness()
  const browserNeed = browserTierNeed(readiness)
  const searchable = searchableSources(sources, !!browserNeed)
  const held = browserHeldSources(sources, !!browserNeed)
  const names = searchable.map((s) => s.name)
  // Kept apart from the saved ticks, so a one-off pick from the list doesn't overwrite the person's choice.
  const [onlyName, setOnlyName] = useState<string | null>(null)
  const [seenOnly, setSeenOnly] = useState<Props['only']>(null)
  if (only !== seenOnly) {
    setSeenOnly(only)
    setOnlyName(only?.name ?? null)
  }
  useEffect(() => {
    if (!only) return
    box.current?.scrollIntoView({ block: 'center' })
    box.current?.focus({ preventScroll: true })
  }, [only])
  const [seenShared, setSeenShared] = useState<string | undefined>(undefined)
  if (sharedUrl !== seenShared) {
    setSeenShared(sharedUrl)
    if (sharedUrl) setQuery(sharedUrl.slice(0, MAX_URL_LEN))
  }
  useEffect(() => {
    if (sharedUrl) box.current?.focus()
  }, [sharedUrl])
  const onlyActive = onlyName !== null && names.includes(onlyName) ? onlyName : null
  const selected = onlyActive ? [onlyActive] : selectedSources(names, Array.isArray(excluded) ? excluded : [])
  const running = job.status === 'running'
  // No reattach on 409: the running preview may be another tab's link, and the card would then show that link while
  // importing acts on `opened`.
  const preview = useSourcesJob<UrlPreview>(canLink ? URL_PREVIEW_JOB_ID : null, { reattachOn409: false })
  // The link the preview is for (null: nothing opened yet, or a preview found running on load).
  const [opened, setOpened] = useState<string | null>(null)
  const previewing = preview.status === 'running'
  const text = query.trim()
  const action = searchAction(query, canLink)
  const reason = action.reason ?? (action.link || !ready ? null : searchDisabledReason(names.length, selected.length, remote))
  const busy = action.link ? previewing : running || !ready
  const display = (name: string) => sources.find((s) => s.name === name)?.display_name ?? name
  const library = useAddToLibrary(sources)

  function toggleSource(name: string, on: boolean) {
    const next = on ? selected.filter((n) => n !== name).concat(name) : selected.filter((n) => n !== name)
    // Remember only currently searchable names, so stale ones drop out.
    setExcluded(names.filter((n) => !next.includes(n)))
  }

  useEffect(() => {
    if (!handoff || !ready) return
    setQuery(handoff)
    if (names.length === 0 || selected.length === 0) return
    setShown(RESULTS_PAGE)
    job.start(() => startSearch(handoff, searchSourcesParam(names, selected)))
    // A new name is the only trigger, once the source list is there to pick from.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [handoff, ready])

  function openLink(url: string) {
    setOpened(url)
    preview.start(() => startUrlPreview(url))
  }

  function closePreview() {
    setOpened(null)
    preview.reset()
  }

  function clearLink() {
    closePreview()
    // A title typed since then is kept.
    if (looksLikeUrl(query)) setQuery('')
    box.current?.focus()
  }

  // A web result only fills the box: Baihe opens a page it found on the web when the person presses Open link.
  function fillWithLink(url: string) {
    setQuery(url.slice(0, MAX_URL_LEN))
    box.current?.focus()
  }

  function submit(e: React.FormEvent) {
    e.preventDefault()
    if (reason || busy) return
    if (action.link) return openLink(text)
    // The results belong right under the box; a preview still loading keeps its place and its Cancel.
    if (!previewing) closePreview()
    setShown(RESULTS_PAGE)
    const param = searchSourcesParam(names, selected)
    job.start(() => startSearch(text.slice(0, MAX_TITLE_LEN), param))
  }

  // The docked menu leaves the box too narrow for the full hint. A phone has no docked menu and gives the box its own row.
  const narrow = useMediaQuery('(min-width: 641px) and (max-width: 800px)')
  const result = job.status === 'done' ? job.result : null
  const errors = result ? Object.entries(result.errors ?? {}) : []

  return (
    <>
      <form role="search" className="sources-search" onSubmit={submit} aria-label="Search sources">
        <div className="sources-search-row">
          <input
            ref={box}
            type="search"
            enterKeyHint={action.link ? 'go' : 'search'}
            inputMode="search"
            maxLength={MAX_URL_LEN}
            autoComplete="off"
            spellCheck={false}
            aria-label="Search sources"
            placeholder={narrow ? 'Title or link' : 'Search by title, or paste a link'}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          {/* The card's one primary, until the opened link's own action takes over. */}
          <button type="submit" className={buttonClass(opened === text && preview.status === 'done' ? 'secondary' : 'primary')} disabled={!!reason || busy}>
            {action.label}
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

      {canLink && (
        <UrlBox
          typed={action.link && !reason ? text : null}
          url={opened}
          job={preview}
          display={display}
          onOpen={openLink}
          onOpenSeries={onOpenLinked}
          onClear={clearLink}
          sources={sources}
        />
      )}
      {canLink && developerMode && <p className="muted">No link yet? <a href={routeHref({ name: 'discover' })}>Discover</a> finds titles on official platforms and baihehub.</p>}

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
            <WebSearchFallback key={result.query} query={result.query} onUseLink={canLink ? fillWithLink : null} />
          )}
          {errors.map(([name, err]) => (
            <SourceErrorLine
              key={name}
              copy={describeSourceError(err, display(name), remote)}
              onRetry={() => job.start(() => startSearch(result.query, searchSourcesParam(names, selected)))}
            />
          ))}
          <ErrorBanner error={library.addError} onDismiss={library.clearAddError} />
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
                      return (
                      <Fragment key={key}>
                      {library.action(e, e.title || m.title)}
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
