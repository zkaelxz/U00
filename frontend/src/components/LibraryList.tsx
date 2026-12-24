import { useEffect, useRef, useState, type FormEvent, type ReactNode, type SyntheticEvent } from 'react'

import { api } from '../api/client'
import { getFilterOptions, searchLines } from '../api/library'
import type { DramaSummary } from '../api/types'
import { nameLang } from '../hanScript'
import { usePersistedState } from '../hooks/usePersistedState'
import { Toggle } from './Toggle'
import { useDetailsMenu } from '../hooks/useDetailsMenu'
import { usePcOnly } from '../hooks/usePcOnly'
import { menuUser, useSession } from '../hooks/useSession'
import { readPlace, writePlace } from './libraryPlace'
import { languageLabel, mediaTypeLabel, statusLabel, tagLabel, visibleTags } from '../labels'
import { lineNumber } from '../lineNumber'
import { routeHref } from '../router'
import { MAX_SELECTION, allSelected, selectAllVisible, selectIds, selectRange, toggleLibraryId, visibleTitles } from '../pages/libraryAdmin/libraryAdmin'
import { MEDIA_TYPES, SOURCE_LANGUAGES } from '../pages/libraryForm'
import {
  GROUP_BYS, TITLE_SORTS, groupTitles, isGroupBy, limitGroups, isTitleSort, type GroupBy, type TitleSort,
} from '../pages/titleOrder'
import type { LibraryFilterOptions, LibrarySearchHit } from '../types/library'
import { Badge } from './Badge'
import { Card } from './Card'
import { CoverGrid } from './CoverGrid'
import { DramaCards } from './DramaCards'
import { ErrorBanner } from './ErrorBanner'
import { isForbidden, LINES_READ_FORBIDDEN } from './errorMessages'
import { iconProps } from './iconProps'
import './libraryParity.css'
import {
  NO_MORE_FILTERS, activeCount, listQuery, moreFilterCount, parseMoreFilters, toggleTag, withCurrent,
  type MoreFilters,
} from './libraryFilters'
import { countDramas, dramaName, hideLibraryBar, keepTextUnmarked, lineHitCount, lineHitHref, listDelay, readAction, ShowCoversContext, withShift, workspaceHref } from './libraryView'
import { SharingControl } from './SharingControl'
import { Sheet } from './Sheet'
import { Paged, ShowMore } from './ShowMore'
import { SHOW_MORE_STEP, useShowMore } from '../hooks/useShowMore'
import { useMediaQuery } from '../hooks/useMediaQuery'
import { buttonClass } from './uiClasses'
import { useLatest } from '../hooks/useLatest'

// Status and quick-filter choices; '' means no filter.
const STATUSES = ['', 'not started', 'aligned', 'translated', 'dubbed', 'exported']
const QUICK_FILTERS = ['', 'Favorite']
// Not a server filter: the page knows which titles have unseen chapters, so the list narrows to them here.
const NEW_CHAPTERS = 'New chapters'
const READING_STATES: [string, string][] = [['', 'Any reading state'], ['not_started', 'Not started'], ['reading', 'In progress'], ['finished', 'Finished']]

type Scope = 'titles' | 'lines'
// 'grid' is the card list (tile left, text right); 'covers' is the big-cover shelf; 'list' is the desktop table.
type View = 'grid' | 'covers' | 'list'

interface Props {
  selectedId: number | null
  onSelect: (id: number) => void
  // Bump to refetch after a create/delete elsewhere on the page.
  reloadKey?: number
  // Library admin selection (omit for a plain list): a Select button turns
  // cards and rows into pick-on-click items.
  checked?: ReadonlySet<number>
  onCheckedChange?: (next: Set<number>) => void
  selectMode?: boolean
  onSelectModeChange?: (on: boolean) => void
  // Every successful load (for pruning the selection and the admin bar).
  onItems?: (items: DramaSummary[]) => void
  // "New drama" from the empty-library card.
  onCreate?: () => void
  // The viewer's visible series (GET /api/series); null until loaded or if it failed.
  series?: { id: number; name: string }[] | null
  // GET /api/series failed: grouping by series falls back to the plain list, with a Retry.
  seriesError?: boolean
  onRetrySeries?: () => void
  // Titles with a saved reading position (the Continue shelf's): cards offer Continue instead of Watch, Listen or Read.
  continuing?: ReadonlySet<number>
  // The titles on screen (expanded groups, display order), for pruning the selection to what the viewer can see.
  onVisible?: (items: DramaSummary[]) => void
  // The page shows a failed load once, with Retry; the list reports it instead of drawing its own line.
  onLoadError: (error: unknown) => void
  // Library ids with unseen chapters; the "New chapters" chip shows only when there are some.
  newTitleIds?: ReadonlySet<number>
}

// Two to three native radios drawn as one segmented control.
function Segmented<T extends string>({ label, name, value, options, onChange }: {
  label: string; name: string; value: T; options: [T, string][]; onChange: (v: T) => void
}) {
  return (
    <fieldset className="segmented">
      <legend className="visually-hidden">{label}</legend>
      {options.map(([v, text]) => (
        <label key={v}>
          <input type="radio" name={name} value={v} checked={value === v} onChange={() => onChange(v)} />
          <span>{text}</span>
        </label>
      ))}
    </fieldset>
  )
}

export function LibraryList({
  selectedId, onSelect, reloadKey = 0, checked, onCheckedChange, selectMode, onSelectModeChange, onItems, onCreate, series = null, seriesError = false,
  onRetrySeries, onVisible, onLoadError, continuing, newTitleIds,
}: Props) {
  const user = menuUser(useSession())?.id ?? null
  const [search, setSearchState] = useState(() => readPlace(user).search)
  const setSearch = (next: string) => {
    setSearchState(next)
    writePlace(user, { search: next })
  }
  // Remembered so that coming back from a title shows the same list; the "filters on" line keeps them from hiding titles unnoticed.
  const [status, setStatus] = usePersistedState<string>('library.filter.status', '')
  const [quickFilter, setQuickFilter] = usePersistedState<string>('library.filter.quick', '')
  const [scope, setScope] = useState<Scope>('titles')
  const [view, setView] = usePersistedState<View>('library.view', 'grid')
  const [showCovers, setShowCovers] = usePersistedState<boolean>('library.showCovers', true)
  const [more, setMore] = usePersistedState<MoreFilters>('library.filter.more', NO_MORE_FILTERS, parseMoreFilters)
  // Remembered in this browser; the suffix is the storage version, bumped if the meaning of a value changes.
  const [storedSort, setSort] = usePersistedState<string>('library.sort.v1', 'added')
  const [storedGroup, setGroupBy] = usePersistedState<string>('library.groupBy.v1', 'none')
  const [collapsedKeys, setCollapsedKeys] = usePersistedState<string[]>('library.groupsCollapsed.v1', [])
  const sort: TitleSort = isTitleSort(storedSort) ? storedSort : 'added'
  const wantedGroup: GroupBy = isGroupBy(storedGroup) ? storedGroup : 'none'
  // Series names come from a second request: until it lands, list ungrouped rather than
  // filing every title under "No series".
  const groupBy: GroupBy = wantedGroup === 'series' && series === null ? 'none' : wantedGroup
  // The select shows what is actually applied once the series list is known to have failed.
  const shownGroup: GroupBy = wantedGroup === 'series' && series === null && seriesError ? 'none' : wantedGroup
  const collapsed = new Set(Array.isArray(collapsedKeys) ? collapsedKeys : [])
  const toggleGroup = (key: string) => {
    const next = new Set(collapsed)
    if (!next.delete(key)) next.add(key)
    setCollapsedKeys([...next])
  }
  const [items, setItems] = useState<DramaSummary[] | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [hits, setHits] = useState<LineHitList | null>(null)
  const [hitsError, setHitsError] = useState<unknown>(null)
  // A slow earlier search must not replace the hits of the one typed after it.
  const lineSearchSeq = useRef(0)
  const phone = useMediaQuery('(max-width: 640px)')
  const [filtersOpen, setFiltersOpen] = useState(false)
  const onItemsRef = useLatest(onItems)
  const onLoadErrorRef = useLatest(onLoadError)
  const onVisibleRef = useLatest(onVisible)
  const selecting = !!checked && !!onCheckedChange
  // The table needs width: a phone saved on List shows cards.
  const table = view === 'list' && !phone
  const covers = view === 'covers'
  const titleSearch = scope === 'titles' ? search : ''
  const filtered = !!(titleSearch.trim() || status || quickFilter) || moreFilterCount(more) > 0
  // Hidden, not unmounted: the saved search, sort and view still apply once the first title exists.
  const emptyLibrary = scope === 'titles' && hideLibraryBar(items?.length ?? null, filtered)

  // The reload the last request went out under; null before the first.
  const lastReload = useRef<number | null>(null)
  useEffect(() => {
    let cancelled = false
    const timer = setTimeout(() => {
      lastReload.current = reloadKey
      api
        .listDramas(listQuery(titleSearch, status, quickFilter === NEW_CHAPTERS ? '' : quickFilter, more))
        .then((resp) => {
          if (!cancelled) {
            setItems(resp.items)
            setError(null)
            onLoadErrorRef.current(null)
            onItemsRef.current?.(resp.items)
          }
        })
        .catch((e: unknown) => {
          if (cancelled) return
          setError(e)
          onLoadErrorRef.current(e)
        })
    }, listDelay(lastReload.current, reloadKey))
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [titleSearch, status, quickFilter, more, reloadKey, onItemsRef, onLoadErrorRef])

  const shown = items && quickFilter === NEW_CHAPTERS ? items.filter((d) => newTitleIds?.has(d.id)) : items
  const allGroups = shown ? groupTitles(shown, groupBy, sort, series ?? []) : []
  // A thousand cards on one page is slow to draw and endless to scroll; the rest come with Show more. The limit comes
  // back to one page when the list is filtered, searched or regrouped.
  // 50 cards were over eleven phone screens of scrolling, so a phone's step is smaller.
  const page = useShowMore(`${titleSearch}|${status}|${quickFilter}|${groupBy}|${sort}|${JSON.stringify(more)}`, phone ? 20 : SHOW_MORE_STEP, {
    read: () => readPlace(user).shown,
    write: (kept) => writePlace(user, { shown: kept }),
  })
  const groups = limitGroups(allGroups, page.limit)
  const totals = new Map(allGroups.map((g) => [g.key, g.items.length]))
  // Select all, the bulk-action count and delete only ever see what is on screen: a collapsed group's titles are not.
  const visible = visibleTitles(groups, collapsed)
  // Where a Shift-click's range starts: the title last picked. Dropped with select mode, so the next round starts fresh.
  const anchor = useRef<number | null>(null)
  useEffect(() => {
    if (!selectMode) anchor.current = null
  }, [selectMode])
  const toggle = (id: number, range = false) => {
    if (!checked || !onCheckedChange) return
    onCheckedChange(range ? selectRange(checked, visible, anchor.current, id) : toggleLibraryId(checked, id))
    anchor.current = id
  }
  const allChecked = !!checked && allSelected(checked, visible)
  const toggleAll = () => onCheckedChange?.(allChecked ? new Set() : selectAllVisible(visible).ids)
  const visibleKey = visible.map((d) => d.id).join(',')
  useEffect(() => {
    if (items) onVisibleRef.current?.(visible)
    // visibleKey stands for the list's contents.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visibleKey, items === null])

  const submit = (e: FormEvent) => {
    e.preventDefault()
    const term = search.trim()
    if (scope !== 'lines' || !term) return
    const seq = ++lineSearchSeq.current
    searchLines(term).then(
      (r) => { if (seq === lineSearchSeq.current) { setHits({ term, items: r.items, more: !!r.more }); setHitsError(null) } },
      (err: unknown) => { if (seq === lineSearchSeq.current) setHitsError(err) },
    )
  }

  const clearFilters = () => {
    setSearch('')
    setStatus('')
    setQuickFilter('')
    setMore(NO_MORE_FILTERS)
  }

  // Select mode works the same in every view: a click or tap on a card or row picks it, and a hidden checkbox keeps it keyboard and screen-reader reachable.
  const checking = selecting && !!selectMode
  const selectControls = selecting && items && items.length > 0 && scope === 'titles' && (
    selectMode ? (
      <>
        <button type="button" className={buttonClass('ghost', 'sm')} onClick={toggleAll}>
          {allChecked ? 'Select none' : 'Select all'}
        </button>
        {!phone && (
          <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => { onSelectModeChange?.(false); onCheckedChange?.(new Set()) }}>
            Done selecting
          </button>
        )}
      </>
    ) : onSelectModeChange && (
      <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => onSelectModeChange(true)}>
        Select
      </button>
    )
  )

  // One group's titles (or the whole list): cards, or on desktop the table.
  const listView = (list: DramaSummary[]) => covers ? (
    <CoverGrid
      items={list}
      selectedId={selectedId}
      onSelect={onSelect}
      selectMode={selecting && selectMode}
      checked={checked}
      onToggle={toggle}
      continuing={continuing}
    />
  ) : !table ? (
    <DramaCards
      items={list}
      selectedId={selectedId}
      onSelect={onSelect}
      selectMode={selecting && selectMode}
      checked={checked}
      onToggle={toggle}
      continuing={continuing}
    />
  ) : (
                <div className="table-scroll drama-table">
                  <table>
                    <thead>
                      <tr>
                        <th className="title-col">Title</th>
                        <th>Type</th>
                        <th>Language</th>
                        <th>Released</th>
                        <th>Status</th>
                        <th className="tags-col">Tags</th>
                        <th><span className="visually-hidden">Actions</span></th>
                      </tr>
                    </thead>
                    <tbody onMouseDown={checking ? keepTextUnmarked : undefined}>
                      {list.map((d) => {
                        const title = dramaName(d)
                        const read = readAction(d)
                        return (
                          <tr
                            key={d.id}
                            className={rowClass(d.id === selectedId, checking, checking && !!checked?.has(d.id))}
                            onClick={checking ? (e) => { if (!(e.target as HTMLElement).closest('a, button, input, select, summary')) toggle(d.id, e.shiftKey) } : undefined}
                          >
                            <td className="title-col">
                              {checking && (
                                <input type="checkbox" className="visually-hidden" aria-label={`Select ${title}`} checked={!!checked?.has(d.id)} onChange={(e) => toggle(d.id, withShift(e))} />
                              )}
                              <a className="table-title" href={workspaceHref(d.id)} lang={nameLang(title, d)}>{title}</a>
                              {d.title_en && d.title_zh && <div className="muted" lang={nameLang(d.title_zh, d)}>{d.title_zh}</div>}
                              <SharingControl kind="drama" id={d.id} title={title} isPrivate={d.is_private} ownedByMe={d.owned_by_me} seriesId={d.series_id} />
                            </td>
                            <td>{mediaTypeLabel(d.media_type)}</td>
                            <td>{languageLabel(d.source_language)}</td>
                            <td>{d.release_date}</td>
                            <td>{d.status && <Badge kind="status" value={d.status} />}</td>
                            <td className="tags-col">{visibleTags(d.custom_tags).join(', ')}</td>
                            <td className="row-actions">
                              <a className={buttonClass('ghost', 'sm')} href={read.href} aria-label={`${read.label} ${title}`}>{read.label}</a>
                              <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => onSelect(d.id)} aria-label={`Details: ${title}`}>
                                Details
                              </button>
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
  )

  const activeFilters = activeCount(status, more)
  // The search shows in its own box, so it is not counted here.
  const filtersOn = activeFilters + (quickFilter ? 1 : 0)
  const filterFields = (active: boolean) => (
    <FilterFields status={status} onStatus={setStatus} value={more} onChange={setMore} reloadKey={reloadKey} active={active} />
  )
  const filtersMenu = <FiltersMenu count={activeFilters}>{(open) => filterFields(open)}</FiltersMenu>
  const scopeControl = (
    <Segmented<Scope>
      label="Search in" name="library-scope" value={scope} onChange={setScope}
      options={[['titles', 'Titles'], ['lines', 'Lines']]}
    />
  )
  const sortIcon = <SortIcon sort={sort} onSort={setSort} />
  const quickChips = scope === 'titles' && !emptyLibrary && (
    <QuickChips filter={quickFilter} onFilter={setQuickFilter} withNew={!!newTitleIds && newTitleIds.size > 0} group={shownGroup} onGroup={setGroupBy} />
  )
  const searchBox = <SearchBox lines={scope === 'lines'} phone={phone} value={search} onChange={setSearch} />
  const viewControl = (
    <Segmented<View>
      label="View" name="library-view" value={phone && view === 'list' ? 'grid' : view} onChange={setView}
      options={phone ? [['grid', 'Cards'], ['covers', 'Covers']] : [['grid', 'Cards'], ['covers', 'Covers'], ['list', 'List']]}
    />
  )
  // The List view has no pictures, so the switch shows only for Cards and Covers.
  const coversControl = (phone || view !== 'list') && <CoversSwitch on={showCovers} onChange={setShowCovers} />

  return (
    <ShowCoversContext.Provider value={showCovers}>
    <section className="library-list" aria-labelledby="library-heading">
      <h2 id="library-heading" className="visually-hidden">Titles</h2>
      <form className="library-toolbar" role="search" onSubmit={submit} hidden={emptyLibrary}>
        {phone ? searchBox : (
          <div className="toolbar-row">
            {searchBox}
            {scopeControl}
            {scope === 'titles' && (
              <>
                {filtersMenu}
                {sortIcon}
              </>
            )}
            <div className="toolbar-end">
              {scope === 'titles' && viewControl}
              {scope === 'titles' && coversControl}
              {selectControls}
            </div>
          </div>
        )}
        {phone && (
          <div className="toolbar-row">
            <button type="button" className={buttonClass('secondary')} onClick={() => setFiltersOpen(true)}>
              Filters{activeFilters > 0 && ` (${activeFilters})`}
            </button>
            {scope === 'titles' && sortIcon}
            {scope === 'titles' && viewControl}
            {scope === 'titles' && coversControl}
            <div className="toolbar-end">{selectControls}</div>
          </div>
        )}
      </form>
      {quickChips && <div className="quick-row">{quickChips}</div>}
      {scope === 'titles' && !emptyLibrary && filtersOn > 0 && (
        <p className="muted filters-on" data-testid="filters-on">
          {filtersOn === 1 ? '1 filter on' : `${filtersOn} filters on`} ·{' '}
          <button type="button" className={buttonClass('ghost', 'sm')} aria-label="Clear the filters that are on" onClick={clearFilters}>Clear</button>
        </p>
      )}
      <Sheet open={phone && filtersOpen} title="Filters" onClose={() => setFiltersOpen(false)}>
        <div className="filter-sheet">
          {scopeControl}
          {scope === 'titles' && (
            filterFields(filtersOpen)
          )}
        </div>
      </Sheet>

      {scope === 'lines' ? (
        <LineHits hits={hits} error={hitsError} />
      ) : (
        <>
          {wantedGroup === 'series' && series === null && seriesError && (
            <p className="status-line warn" role="status" data-testid="series-load-failed">
              <span>Series could not be loaded; showing the plain list.</span>
              {onRetrySeries && <button type="button" className={buttonClass('ghost', 'sm')} onClick={onRetrySeries}>Retry</button>}
            </p>
          )}
          {!error && items === null && <SkeletonGrid />}
          {!error && items && (
            <>
              <p className="muted list-count" data-testid="drama-count">{countDramas((shown ?? items).length)}</p>
              {selecting && items.length > MAX_SELECTION && (
                <p className="muted">At most {MAX_SELECTION} at a time.</p>
              )}
              {/* A member's empty library is explained once, by the page's own note. */}
              {items.length === 0 && !filtered && onCreate && (
                <Card title="No titles yet" meta="Add one to start transcribing, translating or reading.">
                  <div className="actions">
                    {/* The page's own + Add (a phone's bar) is the primary one. */}
                    <button type="button" className={buttonClass('secondary')} onClick={onCreate}>Add</button>
                  </div>
                </Card>
              )}
              {(shown ?? items).length === 0 && filtered && (
                <div className="empty-note">
                  <p>No titles match.</p>
                  <button type="button" className={buttonClass('ghost', 'sm')} onClick={clearFilters}>Clear filters</button>
                </div>
              )}
              {(shown ?? items).length > 0 && groups.map((g) => (
                g.label === '' ? <div key={g.key}>{listView(g.items)}</div> : (
                  <section key={g.key} className="title-group" aria-label={g.label} data-testid="title-group">
                    <h3 className="title-group-head">
                      {checking && !collapsed.has(g.key) && (
                        <label className="check-hit">
                          <input
                            type="checkbox"
                            aria-label={`Select all in ${g.label}`}
                            checked={!!checked && allSelected(checked, g.items)}
                            onChange={() => checked && onCheckedChange?.(selectIds(checked, g.items))}
                          />
                        </label>
                      )}
                      <button
                        type="button"
                        className="title-group-toggle"
                        aria-expanded={!collapsed.has(g.key)}
                        onClick={() => toggleGroup(g.key)}
                      >
                        <span aria-hidden="true">{collapsed.has(g.key) ? '▸' : '▾'}</span>
                        <span className="title-group-name">{g.label}</span>
                        <span className="muted">{(totals.get(g.key) ?? g.items.length) === 1 ? '1 title' : `${totals.get(g.key) ?? g.items.length} titles`}{g.mix && ` · ${g.mix}`}</span>
                      </button>
                      {g.seriesId !== undefined && (
                        <SeriesGroupLinks id={g.seriesId} label={g.label} />
                      )}
                    </h3>
                    {!collapsed.has(g.key) && listView(g.items)}
                  </section>
                )
              ))}
              {items.length > 0 && <ShowMore shown={groups.reduce((n, g) => n + g.items.length, 0)} total={(shown ?? items).length} onMore={page.more} testId="library-more" />}
            </>
          )}
        </>
      )}
    </section>
    </ShowCoversContext.Provider>
  )
}

// Delete is PC only on the server, so it isn't offered away from the PC.
function SeriesGroupLinks({ id, label }: { id: number; label: string }) {
  const pc = usePcOnly()
  const settings = (tab: 'settings') => routeHref({ name: 'series', id, tab })
  return (
    <span className="title-group-links">
      <a className="title-group-link" href={routeHref({ name: 'series', id })} aria-label={`Open series ${label}`}>Open series</a>
      <a className="title-group-link" href={settings('settings')} aria-label={`Rename series ${label}`}>Rename</a>
      {pc !== 'remote' && (
        <a className="title-group-link" href={settings('settings')} aria-label={`Delete series ${label}`}>Delete</a>
      )}
    </span>
  )
}

type LineHitList = { term: string; items: LibrarySearchHit[]; more: boolean }

function LineHits({ hits, error }: { hits: LineHitList | null; error: unknown }) {
  return (
    <div className="line-hits">
      {isForbidden(error) ? <p className="muted" role="status">{LINES_READ_FORBIDDEN}</p> : <ErrorBanner error={error} />}
      {hits === null && !error && <p className="muted">Type a word or phrase and press Enter to search every title's lines.</p>}
      {hits && <p className="muted" data-testid="search-count">{lineHitCount({ count: hits.items.length, more: hits.more })}</p>}
      {hits && hits.items.length > 0 && (
        <Paged items={hits.items} testId="line-hits-more">
          {(visible) => (
        <ul className="line-hit-list">
          {visible.map((h) => (
            <li key={`${h.drama_id}-${h.idx}`}>
              <div className="line-hit-head">
                <a href={lineHitHref(h.drama_id, hits.term)}>{dramaName({ ...h, id: h.drama_id })}</a>
                <span className="muted">Line {lineNumber(h.idx)}</span>
              </div>
              {h.zh && <p className="line-hit-zh">{h.zh}</p>}
              {h.en && <p className="muted">{h.en}</p>}
            </li>
          ))}
        </ul>
          )}
        </Paged>
      )}
    </div>
  )
}

// Built from the loaded card's own classes (title, original title, type, pills, footer buttons) with
// the text hidden, so the grid keeps its height when the titles arrive instead of jumping.
function SkeletonGrid() {
  return (
    <div role="status" aria-busy="true">
      <span className="visually-hidden">Loading titles…</span>
      <ul className="drama-grid skeleton" aria-label="Loading titles">
        {Array.from({ length: 6 }, (_, i) => (
          <li key={i} className="drama-card" aria-hidden="true">
            <div className="drama-tile" />
            <div className="drama-card-main">
              <span className="drama-card-title skeleton-text">Title</span>
              <p className="drama-card-orig skeleton-text short">Original</p>
              <p className="drama-card-type skeleton-text short">Type</p>
              <div className="pill-row"><Badge>Status</Badge><Badge>Language</Badge></div>
              <div className="drama-card-foot">
                <span className={buttonClass('ghost', 'sm')}>Read</span>
                <span className={buttonClass('ghost', 'sm')}>Details</span>
              </div>
            </div>
          </li>
        ))}
      </ul>
    </div>
  )
}

// The quick filters, then the grouping choices, in one chip row.
function QuickChips({ filter, onFilter, withNew, group, onGroup }: {
  filter: string
  withNew: boolean
  onFilter: (next: string) => void
  group: string
  onGroup: (next: string) => void
}) {
  return (
    <div className="quick-chips" role="group" aria-label="Filter and group">
      {[...QUICK_FILTERS, ...(withNew || filter === NEW_CHAPTERS ? [NEW_CHAPTERS] : [])].map((q) => (
        <button key={q} type="button" className="quick-chip" aria-pressed={filter === q} onClick={() => onFilter(q)}>
          {q === NEW_CHAPTERS ? q : q ? tagLabel(q) : 'All titles'}
        </button>
      ))}
      <span className="quick-sep" aria-hidden="true" />
      <span role="group" aria-label="Group by" className="quick-group">
        {GROUP_BYS.map(([id, label]) => (
          <button key={id} type="button" className="quick-chip" aria-pressed={group === id} onClick={() => onGroup(id)}>
            {id === 'none' ? 'No grouping' : `By ${label.toLowerCase()}`}
          </button>
        ))}
      </span>
    </div>
  )
}

function CoversSwitch({ on, onChange }: { on: boolean; onChange: (next: boolean) => void }) {
  return (
    <span className="covers-switch">
      <Toggle id="library-show-covers" checked={on} onChange={onChange} />
      <label htmlFor="library-show-covers">Show covers</label>
    </span>
  )
}

// The select sits invisibly over the icon, so a tap opens the platform's own picker.
function SortIcon({ sort, onSort }: { sort: TitleSort; onSort: (next: string) => void }) {
  return (
    <label className="sort-icon" title="Sort order">
      {/* Sort order, not upload/download or sync. */}
      <svg {...iconProps(20)}>
        <path d="M8 20V4M4 8l4-4 4 4M16 4v16M12 16l4 4 4-4" />
      </svg>
      <select aria-label="Sort by" value={sort} onChange={(e) => onSort(e.target.value)}>
        {TITLE_SORTS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </select>
    </label>
  )
}

function SearchBox({ lines, phone, value, onChange }: { lines: boolean; phone: boolean; value: string; onChange: (next: string) => void }) {
  const label = lines ? 'Search all lines' : 'Search titles, people, tags and series'
  // A phone-width box cuts the longer text, so it shows a shorter one; the accessible name stays full.
  const placeholder = lines ? (phone ? 'Search every line' : 'Search every line, then press Enter') : phone ? 'Search titles, people, tags' : label
  return (
    <div className="toolbar-search">
      <input
        type="search"
        placeholder={placeholder}
        aria-label={label}
        maxLength={200}
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
      {lines && <button type="submit" className={buttonClass('secondary')}>Search</button>}
    </div>
  )
}

function rowClass(open: boolean, pickable: boolean, picked: boolean): string | undefined {
  return [open && 'selected', pickable && 'pickable', picked && 'picked'].filter(Boolean).join(' ') || undefined
}

// Language, status, author and type in one menu, so the toolbar stays one row on a computer.
function FiltersMenu({ count, children }: { count: number; children: (open: boolean) => ReactNode }) {
  const ref = useDetailsMenu()
  const [open, setOpen] = useState(false)
  const [alignEnd, setAlignEnd] = useState(false)
  const onToggle = (e: SyntheticEvent<HTMLDetailsElement>) => {
    const d = e.currentTarget
    setOpen(d.open)
    // On a narrow window the toolbar wraps and puts Filters near the right edge, where a left-anchored panel runs off screen.
    if (d.open) setAlignEnd(d.getBoundingClientRect().left + (d.lastElementChild?.scrollWidth ?? 0) > window.innerWidth - 16)
  }
  return (
    <details ref={ref} className={alignEnd ? 'filters-menu align-end' : 'filters-menu'} onToggle={onToggle}>
      <summary className={buttonClass('secondary')}>Filters{count > 0 && ` (${count})`}</summary>
      <div className="filters-menu-panel" role="group" aria-label="Filters">{children(open)}</div>
    </details>
  )
}

// The author and tag choices load when the fields are first shown (`active`), and again after a create/delete.
function FilterFields({ status, onStatus, value, onChange, reloadKey, active }: {
  status: string
  onStatus: (next: string) => void
  value: MoreFilters
  onChange: (next: MoreFilters) => void
  reloadKey: number
  active: boolean
}) {
  const [options, setOptions] = useState<LibraryFilterOptions | null>(null)
  const [error, setError] = useState(false)
  useEffect(() => {
    if (!active) return
    let cancelled = false
    getFilterOptions().then(
      (o) => {
        if (!cancelled) {
          setOptions(o)
          setError(false)
        }
      },
      () => !cancelled && setError(true),
    )
    return () => {
      cancelled = true
    }
  }, [active, reloadKey])

  const set = (key: Exclude<keyof MoreFilters, 'tags'>) => (e: { target: { value: string } }) =>
    onChange({ ...value, [key]: e.target.value })
  const n = activeCount(status, value)
  return (
    <>
      <div className="filters">
        <select aria-label="Language" value={value.source_language} onChange={set('source_language')}>
          <option value="">Any language</option>
          {SOURCE_LANGUAGES.map((l) => (
            <option key={l} value={l}>{languageLabel(l)}</option>
          ))}
        </select>
        <select aria-label="Status" value={status} onChange={(e) => onStatus(e.target.value)}>
          {STATUSES.map((s) => (
            <option key={s} value={s}>{s ? statusLabel(s) : 'Any status'}</option>
          ))}
        </select>
        <select aria-label="Studio" value={value.studio} onChange={set('studio')}>
          <option value="">Any studio</option>
          {withCurrent(options?.studios ?? [], value.studio).map((c) => (
            <option key={c} value={c}>{c}</option>
          ))}
        </select>
        <select aria-label="Reading state" value={value.reading_state} onChange={set('reading_state')}>
          {READING_STATES.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
        </select>
        <select aria-label="Author" value={value.author} onChange={set('author')}>
          <option value="">Any author</option>
          {withCurrent(options?.authors ?? [], value.author).map((c) => (
            <option key={c} value={c}>{c}</option>
          ))}
        </select>
        <select aria-label="Voice actor" value={value.voice_actor} onChange={set('voice_actor')}>
          <option value="">Any voice actor</option>
          {withCurrent(options?.voice_actors ?? [], value.voice_actor).map((c) => (
            <option key={c} value={c}>{c}</option>
          ))}
        </select>
        <select aria-label="Type" value={value.media_type} onChange={set('media_type')}>
          <option value="">Any type</option>
          {withCurrent(MEDIA_TYPES, value.media_type).map((t) => (
            <option key={t} value={t}>{mediaTypeLabel(t)}</option>
          ))}
        </select>
      </div>
      {options && visibleTags(options.custom_tags).length > 0 && (
        <fieldset className="tag-filter">
          <legend>Custom tags (all must match)</legend>
          {visibleTags(options.custom_tags).map((t) => (
            <label key={t} className="check">
              <input
                type="checkbox"
                checked={value.tags.includes(t)}
                onChange={() => onChange({ ...value, tags: toggleTag(value.tags, t) })}
              />
              {t}
            </label>
          ))}
        </fieldset>
      )}
      {error && <p className="muted">Couldn't load the studio, author, voice actor and tag choices.</p>}
      {n > 0 && (
        <button type="button" className="link" onClick={() => { onStatus(''); onChange(NO_MORE_FILTERS) }}>
          Clear these filters
        </button>
      )}
    </>
  )
}
