import { useRef, useState } from 'react'

import { startBrowse, startSearch } from '../../api/sources'
import { usePersistedState } from '../../hooks/usePersistedState'
import { ErrorBanner } from '../../components/ErrorBanner'
import { buttonClass } from '../../components/uiClasses'
import type { BrowseResult, OpenSeries, SearchResult, SourceSummary } from '../../types/sources'
import { openerKey } from './sourcesFormat'
import { SearchCover } from './SearchCover'
import { PhoneList, PhoneSites, type PhoneSite } from './PhoneSites'
import { inPhoneShell } from '../../phoneShell'
import { useAddToLibrary } from './useAddToLibrary'
import type { SourcesJob } from './useSourcesJob'

type Entries = BrowseResult['entries']
type List = BrowseResult['list']

/**
 * "Browse a site": pick a site, then its Popular or Latest list as a grid of covers.
 * A cover opens the series panel a search result does; pressing and holding one selects it, and a bar for adding the selection to the Library shows only while something is selected.
 */
export function BrowsePanel({ sources, job, search, onSearchOwner, onOpen }: {
  sources: SourceSummary[]
  job: SourcesJob<BrowseResult>
  /** The page's one title-search job: a search typed here runs on it, limited to this site. */
  search: SourcesJob<SearchResult>
  /** True while this panel shows the search results, so the Search in list below does not show them twice. */
  onSearchOwner: (owns: boolean) => void
  onOpen: (s: OpenSeries, openerKey?: string) => void
}) {
  const browsable = sources.filter((s) => s.enabled && !s.extension_only && (s.supports.popular || s.supports.latest))
  const [picked, setPicked] = useState('')
  const [list, setList] = useState<List>('popular')
  const [searching, setSearching] = useState(false)
  const [typed, setTyped] = useState('')
  const [asked, setAsked] = useState('')
  const [everywhere, setEverywhere] = useState(false)
  // Pages already loaded for the open list; "Load more" appends instead of replacing, and a new site or list starts over.
  const [loaded, setLoaded] = useState<{ key: string; pages: Record<number, Entries> }>({ key: '', pages: {} })
  const [lastResult, setLastResult] = useState<BrowseResult | null>(null)
  const [phoneSite, setPhoneSite] = useState<PhoneSite | null>(null)
  const library = useAddToLibrary(sources)
  // Pinned sites lead the list, then the one opened last; kept in this browser only.
  const [pinned, setPinned] = usePersistedState<string[]>('browse.pinned', [])
  const [lastUsed, setLastUsed] = usePersistedState<string>('browse.last', '')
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

  const leaveSearch = () => { setSearching(false); onSearchOwner(false) }
  const go = (name: string, kind: List, page: number) => {
    leaveSearch()
    setList(kind)
    job.start(() => startBrowse(name, kind, page))
  }
  const submit = (name: string) => {
    const q = typed.trim()
    if (!q) return
    setAsked(q)
    onSearchOwner(true)
    search.start(() => startSearch(q, everywhere ? undefined : [name]))
  }
  const pick = (s: SourceSummary) => {
    setPicked(s.name)
    setLastUsed(s.name)
    go(s.name, s.supports.popular ? 'popular' : 'latest', 1)
  }

  const rank = (name: string) => (pinned.includes(name) ? 0 : name === lastUsed ? 1 : 2)

  if (!source) {
    return (
      <section className="sources-browse" aria-label="Browse a site">
        <h2>Browse a site</h2>
        <ul className="browse-sites">
          {[...browsable].sort((a, b) => rank(a.name) - rank(b.name)).map((s) => (
            <li key={s.name} className="browse-site-row">
              <button type="button" className="browse-site" onClick={() => pick(s)}>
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
  const searchRunning = search.status === 'running'
  const searched = search.status === 'done' ? search.result : null
  const found = searching && searched && searched.query === asked
    ? searched.results.flatMap((m) => m.entries).filter((e) => everywhere || e.source === source.name)
    : []
  const lastPageEmpty = open && loaded.pages[lastPage]?.length === 0

  return (
    <section className="sources-browse" aria-label="Browse a site">
      <div className="browse-head">
        <button type="button" className="browse-back" aria-label="All sites" onClick={() => { leaveSearch(); setPicked('') }}>‹</button>
        <h2>{source.display_name}</h2>
      </div>
      <div className="browse-segment" role="group" aria-label="List">
        {source.supports.popular && (
          <button type="button" aria-pressed={!searching && list === 'popular'} disabled={running} onClick={() => go(source.name, 'popular', 1)}>Popular</button>
        )}
        {source.supports.latest && (
          <button type="button" aria-pressed={!searching && list === 'latest'} disabled={running} onClick={() => go(source.name, 'latest', 1)}>Latest</button>
        )}
        <button type="button" aria-pressed={searching} onClick={() => setSearching(true)}>Search</button>
      </div>
      {searching && (
        <form className="browse-search" role="search" onSubmit={(e) => { e.preventDefault(); submit(source.name) }}>
          <input type="search" aria-label={`Search ${source.display_name}`} placeholder={`Search ${source.display_name}`} value={typed} onChange={(e) => setTyped(e.target.value)} />
          <label className="browse-all"><input type="checkbox" checked={everywhere} onChange={(e) => setEverywhere(e.target.checked)} /> All sources</label>
          <button type="submit" className={buttonClass('primary')} disabled={searchRunning || !typed.trim()}>Search</button>
        </form>
      )}
      <ErrorBanner error={searching ? (search.startError ?? search.error) : (job.startError ?? job.error)} onDismiss={searching ? search.clearStartError : job.clearStartError} describe={{ serverText: true }} />
      <ErrorBanner error={library.addError} onDismiss={library.clearAddError} />
      <CoverGrid key={`${source.name}:${searching ? 'search' : list}`} entries={searching ? found : entries} library={library} onOpen={onOpen} />
      {searching && searchRunning && <p className="muted" role="status">Searching…</p>}
      {searching && !searchRunning && asked && search.status === 'done' && found.length === 0 && <p className="muted">Nothing found{everywhere ? '' : ` on ${source.display_name}`}.</p>}
      {!searching && running && <p className="muted" role="status">Loading the list…</p>}
      {!searching && open && !running && lastPageEmpty && <p className="muted">That is the end of the list.</p>}
      {!searching && open && !running && !lastPageEmpty && entries.length > 0 && (
        <div className="actions">
          <button type="button" className={buttonClass('secondary')} onClick={() => go(source.name, list, lastPage + 1)}>Load more</button>
        </div>
      )}
    </section>
  )
}

type Library = ReturnType<typeof useAddToLibrary>

// A press held this long selects a cover instead of opening it.
const HOLD_MS = 450

function CoverGrid({ entries, library, onOpen }: { entries: Entries; library: Library; onOpen: (s: OpenSeries, openerKey?: string) => void }) {
  const [selected, setSelected] = useState<string[]>([])
  const [adding, setAdding] = useState(false)
  const timer = useRef<number | null>(null)
  // The click that ends a long press must not also open the series.
  const held = useRef(false)
  const keyOf = (e: Entries[number]) => `${e.source}:${e.series_id}`
  const stop = () => { if (timer.current != null) { window.clearTimeout(timer.current); timer.current = null } }
  const toggle = (key: string) => setSelected((cur) => (cur.includes(key) ? cur.filter((k) => k !== key) : [...cur, key]))
  const chosen = entries.filter((e) => selected.includes(keyOf(e)))
  const targets = [...new Set(chosen.map((e) => library.stateOf(e).target))]
  const addChosen = async () => {
    setAdding(true)
    await library.addMany(chosen.map((e) => ({ entry: e, title: e.title })))
    setAdding(false)
    setSelected([])
  }
  return (
    <>
      <ul className="browse-grid" data-testid="browse-results">
        {entries.map((e) => {
          const st = library.stateOf(e)
          const inLibrary = st.dramaId != null || st.followed
          const key = keyOf(e)
          const isSelected = selected.includes(key)
          const selectable = st.canAdd && !inLibrary
          return (
            <li key={e.series_id} className={inLibrary ? 'is-added' : isSelected ? 'is-selected' : undefined}>
              <button
                type="button"
                className="browse-card"
                aria-label={e.title}
                aria-pressed={selected.length > 0 && selectable ? isSelected : undefined}
                data-opener={openerKey(e.source, e.series_id)}
                onPointerDown={() => {
                  held.current = false
                  if (!selectable) return
                  stop()
                  timer.current = window.setTimeout(() => { held.current = true; toggle(key) }, HOLD_MS)
                }}
                onPointerUp={stop}
                onPointerLeave={stop}
                onPointerCancel={stop}
                onContextMenu={(ev) => { if (selectable) ev.preventDefault() }}
                onClick={() => {
                  if (held.current) { held.current = false; return }
                  if (selected.length > 0 && selectable) { toggle(key); return }
                  onOpen({ source: e.source, series_id: e.series_id, title: e.title }, openerKey(e.source, e.series_id))
                }}
              >
                <span className="browse-cover">
                  <SearchCover entry={e} />
                  {inLibrary && <span className="browse-tick" aria-label={st.followed ? 'In Following' : 'In your Library'}>✓</span>}
                  {isSelected && <span className="browse-tick" aria-label="Selected">✓</span>}
                </span>
                <span className="browse-title">{e.title}</span>
              </button>
            </li>
          )
        })}
      </ul>
      {selected.length > 0 && (
        <div className="browse-selbar" role="region" aria-label="Selected titles">
          <button type="button" className={buttonClass('ghost', 'sm')} aria-label="Clear selection" onClick={() => setSelected([])}>✕</button>
          <span role="status">{selected.length} selected</span>
          <button type="button" className={buttonClass('primary', 'sm')} disabled={adding || chosen.length === 0} onClick={addChosen}>
            {adding ? 'Adding…' : `Add to ${targets.length === 1 ? targets[0] : 'Library'} (${chosen.length})`}
          </button>
        </div>
      )}
    </>
  )
}
