import { useEffect, useRef, useState } from 'react'

import { api } from '../../api/client'
import { coverThumbUrl } from '../../api/metadata'
import { startSearch } from '../../api/sources'
import { startUrlPreview, URL_PREVIEW_JOB_ID } from '../../api/sourcesImport'
import type { DramaSummary } from '../../api/types'
import { Badge } from '../../components/Badge'
import { ButtonLink } from '../../components/Button'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { humanize } from '../../components/labels'
import { Section } from '../../components/Section'
import { Toggle } from '../../components/Toggle'
import { buttonClass } from '../../components/uiClasses'
import { useDeveloperMode } from '../../hooks/developerMode'
import { useHolds } from '../../hooks/useHolds'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { usePersistedState } from '../../hooks/usePersistedState'
import { useReadiness } from '../../hooks/useReadiness'
import { routeHref } from '../../router'
import { isComicType } from '../comic/comicLogic'
import { browserTierNeed } from '../readiness/needs'
import { SearchCover } from './SearchCover'
import { NeedsInstall } from '../readiness/NeedsInstall'
import type { OpenSeries, SearchResult, SourceSummary } from '../../types/sources'
import type { UrlPreview } from '../../types/sourcesImport'
import { RESULTS_PAGE, browserHeldSources, describeSourceError, excludedAfterBulkPick, groupSourcesByKindAndLanguage, libraryMatchMeta, looksLikeUrl, sourceProgressPercent, resultsHeader, searchAction, searchDisabledReason, searchInSummary, searchSourcesParam, searchableSources, selectedSources, siteResultMeta, siteStatus } from './sourcesFormat'
import type { SourceErrorCopy } from './sourcesFormat'
import { openerKey } from './sourcesFormat'
import { UrlBox } from './UrlBox'
import { MAX_URL_LEN } from './urlImportFormat'
import { useSourcesJob, type SourcesJob } from './useSourcesJob'
import { WebSearchFallback } from './WebSearchFallback'

// The server refuses a longer title.
const MAX_TITLE_LEN = 200
// Library matches sit above the site results, so a long list would push those out of sight.
const LIBRARY_MATCHES = 5

// Browse searches comic and novel sites, so an audio drama or a video from the Library is no match here.
const browsable = (d: DramaSummary) => isComicType(d.media_type) || d.media_type === 'novel'

/** The Library's answer to one search: the matches shown, and how many more it found. */
type LibraryHits = { query: string; items: DramaSummary[]; more: number }

/** A title already in the Library that matches the search: its cover, how far it is read, and Open. */
function LibraryMatch({ drama }: { drama: DramaSummary }) {
  const [broken, setBroken] = useState(false)
  const title = drama.title_en || drama.title_zh || `Title ${drama.id}`
  return (
    <li>
      {drama.has_cover_art && !broken
        ? <img className="source-cover" src={coverThumbUrl(drama.id)} alt="" loading="lazy" onError={() => setBroken(true)} />
        : <span className="source-cover" aria-hidden="true" />}
      <span className="source-result-text">
        <strong>{title}</strong>
        <span className="muted">{libraryMatchMeta(humanize('mediaType', drama.media_type), drama.read_percent)}</span>
      </span>
      <ButtonLink size="sm" href={routeHref({ name: 'drama', id: drama.id, stage: null })} aria-label={`Open ${title} in your Library`}>
        Open
      </ButtonLink>
    </li>
  )
}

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

/** Browse's one box: a title searches the Library and the sites, a link opens its preview (UrlBox) under the box. */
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
  const holdsLibrary = useHolds('library.read')
  // The Library answers at once, so its matches show while the paced site search still runs.
  const [libraryHits, setLibraryHits] = useState<LibraryHits | null>(null)
  // A slow answer to an earlier search must not land under a newer one.
  const librarySearch = useRef(0)

  function searchLibrary(q: string) {
    const ask = ++librarySearch.current
    setLibraryHits(null)
    if (!holdsLibrary) return
    // A Library that can't be read just adds nothing: the site search carries on and reports its own problems.
    // Progress stays on: without it the server sends no reading marks, and every match would read "not started".
    api.listDramas({ search: q }).then(
      (r) => {
        if (ask !== librarySearch.current) return
        const matches = r.items.filter(browsable)
        setLibraryHits({ query: q, items: matches.slice(0, LIBRARY_MATCHES), more: Math.max(0, matches.length - LIBRARY_MATCHES) })
      },
      () => undefined,
    )
  }

  function clearResults() {
    librarySearch.current += 1
    job.reset()
    setLibraryHits(null)
  }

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
    searchLibrary(handoff)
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
    const q = text.slice(0, MAX_TITLE_LEN)
    searchLibrary(q)
    job.start(() => startSearch(q, param))
  }

  // The docked menu leaves the box too narrow for the full hint. A phone has no docked menu and gives the box its own row.
  const narrow = useMediaQuery('(min-width: 641px) and (max-width: 800px)')
  const result = job.status === 'done' ? job.result : null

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
            summary={searchInSummary(selected.length, names.length, holdsLibrary)}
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

      <SearchResults
        result={result}
        library={libraryHits}
        running={running}
        sources={sources}
        remote={remote}
        hidden={resultsHidden}
        shown={shown}
        onShowMore={() => setShown((n) => n + RESULTS_PAGE)}
        onClear={clearResults}
        onRetry={(q) => {
          searchLibrary(q)
          job.start(() => startSearch(q, searchSourcesParam(names, selected)))
        }}
        onOpen={onOpen}
        onUseLink={canLink ? fillWithLink : null}
      />
    </>
  )
}

/**
 * What a search found: titles already in the Library first, then one row per site with how that site is doing and
 * its Open. The Library answers before the paced site search ends, so it can show on its own.
 */
export function SearchResults({ result, library, running = false, sources, remote, hidden, shown, onShowMore, onClear, onRetry, onOpen, onUseLink }: {
  result: SearchResult | null
  // Each search clears the last Library answer first, so this always belongs to the search on show.
  library: LibraryHits | null
  // Clearing can't stop a running site search (its poll would bring the results back), so Clear waits; Cancel stops it.
  running?: boolean
  sources: SourceSummary[]
  remote: boolean
  hidden: boolean
  shown: number
  onShowMore: () => void
  onClear: () => void
  onRetry: (query: string) => void
  onOpen: (series: OpenSeries, opener: string) => void
  onUseLink: ((url: string) => void) | null
}) {
  const display = (name: string) => sources.find((s) => s.name === name)?.display_name ?? name
  const errors = result ? Object.entries(result.errors ?? {}) : []
  const libraryMatches = library?.items ?? []
  const shownQuery = result?.query ?? library?.query ?? ''
  const siteRows = result ? result.results.slice(0, shown).flatMap((m) => m.entries.map((e) => ({ m, e }))) : []
  if (!result && !libraryMatches.length) return null
  return (
    <div className="sources-results" hidden={hidden} data-testid="search-results">
      <div className="list-head">
        <h2>{resultsHeader(shownQuery, errors.length)}</h2>
        {!running && (
          <button type="button" className={buttonClass('ghost', 'sm')} onClick={onClear}>
            Clear
          </button>
        )}
      </div>
      {libraryMatches.length > 0 && (
        <>
          <p className="muted sources-result-group">In your Library</p>
          <ul className="source-results" aria-label="In your Library">
            {libraryMatches.map((d) => <LibraryMatch key={d.id} drama={d} />)}
          </ul>
          {library && library.more > 0 && (
            <p className="muted">
              {library.more} more in your Library. <a href={routeHref({ name: 'library' })}>Open Library</a>
            </p>
          )}
          {result && result.results.length > 0 && <p className="muted sources-result-group">On sites</p>}
        </>
      )}
      {result?.cancelled && <p className="muted">Stopped. Showing what came back before you cancelled.</p>}
      {result && !result.results.length && (
        <p className="muted">{libraryMatches.length ? 'Nothing on the sites.' : `No results for "${result.query}".`}</p>
      )}
      {result && !result.results.length && !result.cancelled && (
        <WebSearchFallback key={result.query} query={result.query} onUseLink={onUseLink} />
      )}
      {result && errors.map(([name, err]) => (
        <SourceErrorLine
          key={name}
          copy={describeSourceError(err, display(name), remote)}
          onRetry={() => onRetry(result.query)}
        />
      ))}
      {siteRows.length > 0 && (
        <ul className="source-results" aria-label={libraryMatches.length > 0 ? 'On sites' : undefined}>
          {siteRows.map(({ m, e }) => {
            const src = sources.find((x) => x.name === e.source)
            const status = siteStatus(src)
            return (
              <li key={`${e.source}:${e.series_id}`}>
                <SearchCover entry={e.cover_url ? e : undefined} />
                <span className="source-result-text">
                  <strong>{e.title || m.title}</strong>
                  <span className="muted">{siteResultMeta(display(e.source), src)}</span>
                </span>
                {status && <Badge tone={status.tone}>{status.text}</Badge>}
                <button
                  type="button"
                  className={buttonClass('secondary', 'sm')}
                  data-opener={openerKey(e.source, e.series_id)}
                  aria-label={`Open on ${display(e.source)}`}
                  onClick={() =>
                    onOpen({ source: e.source, series_id: e.series_id, title: e.title || m.title },
                      openerKey(e.source, e.series_id))
                  }
                >
                  Open
                </button>
              </li>
            )
          })}
        </ul>
      )}
      {result && result.results.length > shown && (
        <button type="button" className={buttonClass('secondary')} onClick={onShowMore}>
          Show {Math.min(RESULTS_PAGE, result.results.length - shown)} more
        </button>
      )}
    </div>
  )
}
