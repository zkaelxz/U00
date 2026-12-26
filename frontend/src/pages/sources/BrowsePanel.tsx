import { useState } from 'react'

import { PAGE_NAMES } from '../../nav/navItems'
import { startBrowse } from '../../api/sources'
import { usePersistedState } from '../../hooks/usePersistedState'
import { useReadiness } from '../../hooks/useReadiness'
import { ErrorBanner } from '../../components/ErrorBanner'
import { buttonClass } from '../../components/uiClasses'
import type { BrowseResult, OpenSeries, SourceSummary } from '../../types/sources'
import { browserTierNeed } from '../readiness/needs'
import { openerKey, searchableSources } from './sourcesFormat'
import { SearchCover } from './SearchCover'
import { PhoneList, PhoneSites, type PhoneSite } from './PhoneSites'
import { inPhoneShell } from '../../phoneShell'
import { useAddToLibrary } from './useAddToLibrary'
import type { SourcesJob } from './useSourcesJob'

type Entries = BrowseResult['entries']
type List = BrowseResult['list']

/**
 * "Browse a site": pick a site, then its Popular or Latest list as a grid of covers.
 * A cover opens the series panel a search result does; the heart adds it to the Library.
 */
export function BrowsePanel({ sources, job, onSearchIn, onOpen }: {
  sources: SourceSummary[]
  job: SourcesJob<BrowseResult>
  /** Points the page's one box at this site. */
  onSearchIn: (name: string) => void
  onOpen: (s: OpenSeries, openerKey?: string) => void
}) {
  const browsable = sources.filter((s) => s.enabled && !s.extension_only && (s.supports.popular || s.supports.latest))
  const [picked, setPicked] = useState('')
  const [list, setList] = useState<List>('popular')
  // Pages already loaded for the open list; "Load more" appends instead of replacing, and a new site or list starts over.
  const [loaded, setLoaded] = useState<{ key: string; pages: Record<number, Entries> }>({ key: '', pages: {} })
  const [lastResult, setLastResult] = useState<BrowseResult | null>(null)
  const [phoneSite, setPhoneSite] = useState<PhoneSite | null>(null)
  const library = useAddToLibrary(sources)
  const { readiness } = useReadiness()
  // Pinned sites lead the list, then the one opened last; kept in this browser only.
  const [pinned, setPinned] = usePersistedState<string[]>('browse.pinned', [])
  const [lastUsed, setLastUsed] = usePersistedState<string>('browse.last', '')
  const [filters, setFilters] = useState<Record<string, string>>({})
  const running = job.status === 'running'
  const result = job.status === 'done' ? job.result : null
  if (result && result !== lastResult) {
    setLastResult(result)
    const key = `${result.source}:${result.list}`
    setLoaded((cur) => ({ key, pages: cur.key === key ? { ...cur.pages, [result.page]: result.entries } : { [result.page]: result.entries } }))
  }
  if (phoneSite) return <PhoneList site={phoneSite} onBack={() => setPhoneSite(null)} />
  if (browsable.length === 0 && !inPhoneShell()) return null
  const source = browsable.find((s) => s.name === picked)

  const go = (name: string, kind: List, page: number, fs: Record<string, string> = filters) => {
    setList(kind)
    job.start(() => startBrowse(name, kind, page, fs))
  }
  const pick = (s: SourceSummary) => {
    // One browse job runs at a time; a start for another site would attach to the running one and show its list here.
    if (running) return
    setFilters({})
    setPicked(s.name)
    setLastUsed(s.name)
    go(s.name, s.supports.popular ? 'popular' : 'latest', 1, {})
  }

  const rank = (name: string) => (pinned.includes(name) ? 0 : name === lastUsed ? 1 : 2)

  if (!source) {
    return (
      <section className="sources-browse" aria-label="Browse a site">
        <h2>Browse a site</h2>
        <ul className="browse-sites">
          {[...browsable].sort((a, b) => rank(a.name) - rank(b.name)).map((s) => (
            <li key={s.name} className="browse-site-row">
              <button type="button" className="browse-site" disabled={running} onClick={() => pick(s)}>
                <span>{s.display_name}</span>
                {lastUsed === s.name && <span className="muted">Last used</span>}
              </button>
              <button
                type="button"
                className="browse-pin"
                aria-pressed={pinned.includes(s.name)}
                aria-label={`${pinned.includes(s.name) ? 'Unpin' : 'Pin'} ${s.display_name}`}
                onClick={() => setPinned(pinned.includes(s.name) ? pinned.filter((n) => n !== s.name) : [...pinned, s.name])}
              >
                {pinned.includes(s.name) ? '★' : '☆'}
              </button>
            </li>
          ))}
        </ul>
        <PhoneSites onOpen={setPhoneSite} />
      </section>
    )
  }

  const pageNumbers = Object.keys(loaded.pages).map(Number).sort((a, b) => a - b)
  const open = loaded.key === `${source.name}:${list}`
  const entries = open ? pageNumbers.flatMap((n) => loaded.pages[n]) : []
  const lastPage = open ? pageNumbers[pageNumbers.length - 1] : 0
  const canSearch = searchableSources([source], !!browserTierNeed(readiness)).length > 0
  const lastPageEmpty = open && loaded.pages[lastPage]?.length === 0

  return (
    <section className="sources-browse" aria-label="Browse a site">
      <div className="browse-head">
        <button type="button" className="browse-back" aria-label="All sites" disabled={running} onClick={() => setPicked('')}>‹</button>
        <h2>{source.display_name}</h2>
      </div>
      <div className="browse-segment" role="group" aria-label="List">
        {source.supports.popular && (
          <button type="button" aria-pressed={list === 'popular'} disabled={running} onClick={() => go(source.name, 'popular', 1)}>Popular</button>
        )}
        {source.supports.latest && (
          <button type="button" aria-pressed={list === 'latest'} disabled={running} onClick={() => go(source.name, 'latest', 1)}>Latest</button>
        )}
        {canSearch && <button type="button" aria-label={`Search ${source.display_name}`} onClick={() => onSearchIn(source.name)}>Search</button>}
      </div>
      {!source.supports.search && <p className="muted">Searching inside this site is not available yet; use Popular or Latest, or paste a link.</p>}
      {Object.keys(source.filter_schema ?? {}).length > 0 && (
        <div className="browse-filters" role="group" aria-label="Filters">
          {Object.entries(source.filter_schema ?? {}).map(([key, options]) =>
            options.map((opt) => {
              const active = filters[key] === opt
              return (
                <button
                  key={`${key}:${opt}`}
                  type="button"
                  className="browse-filter-chip"
                  aria-pressed={active}
                  disabled={running}
                  onClick={() => {
                    const next = active ? { ...filters } : { ...filters, [key]: opt }
                    if (active) delete next[key]
                    setFilters(next)
                    go(source.name, list, 1, next)
                  }}
                >{opt}</button>
              )
            })
          )}
        </div>
      )}
      <ErrorBanner error={job.startError ?? job.error} onDismiss={job.clearStartError} describe={{ serverText: true }} />
      <ErrorBanner error={library.addError} onDismiss={library.clearAddError} />
      <CoverGrid entries={entries} library={library} onOpen={onOpen} />
      {running && (
        <p className="muted" role="status">
          Loading the list… <button type="button" className={buttonClass('secondary')} onClick={() => void job.cancel()}>Cancel</button>
        </p>
      )}
      {open && !running && lastPageEmpty && <p className="muted">That is the end of the list.</p>}
      {open && !running && !lastPageEmpty && entries.length > 0 && (
        <div className="actions">
          <button type="button" className={buttonClass('secondary')} onClick={() => go(source.name, list, lastPage + 1)}>Load more</button>
        </div>
      )}
    </section>
  )
}

type Library = ReturnType<typeof useAddToLibrary>

function CoverGrid({ entries, library, onOpen }: { entries: Entries; library: Library; onOpen: (s: OpenSeries, openerKey?: string) => void }) {
  return (
    <ul className="browse-grid" data-testid="browse-results">
        {entries.map((e) => {
          const st = library.stateOf(e)
          const inLibrary = st.dramaId != null || st.followed
          return (
            <li key={e.series_id} className={inLibrary ? 'is-added' : undefined}>
              <button
                type="button"
                className="browse-card"
                aria-label={e.title}
                data-opener={openerKey(e.source, e.series_id)}
                onClick={() => onOpen({ source: e.source, series_id: e.series_id, title: e.title }, openerKey(e.source, e.series_id))}
              >
                <span className="browse-cover"><SearchCover entry={e} />{inLibrary && <span className="browse-tick" aria-label={st.followed ? `In ${PAGE_NAMES.tracked}` : 'In your Library'}>✓</span>}</span>
                <span className="browse-title">{e.title}</span>
              </button>
              {st.canAdd && !inLibrary && (
                <button type="button" className="browse-heart" aria-label={st.target === PAGE_NAMES.tracked ? `Track: ${e.title}` : `Add to ${st.target}: ${e.title}`} disabled={st.busy} onClick={() => library.add(e, e.title)}>
                  {st.adding ? '…' : '♡'}
                </button>
              )}
            </li>
          )
        })}
      </ul>
  )
}
