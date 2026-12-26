import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from 'react'

import { HelpTip } from '../../../../components/HelpTip'
import { RowMenu } from '../../../../components/RowMenu'
import { Sheet } from '../../../../components/Sheet'
import { buttonClass } from '../../../../components/uiClasses'
import { useMediaQuery } from '../../../../hooks/useMediaQuery'
import { useSimple } from '../../StageContext'
import type { LineFilter } from '../../../../types/review'
import { chipLabel, countsHelp, parseJump, REPLACE_PANEL_ID } from './reviewLogic'
import { TOOLS_BESIDE_LINES } from './reviewToolsTabs'
import { iconProps } from '../../../../components/iconProps'

interface FilterCounts {
  all: number | null
  flagged: number
  untranslated: number
  unreviewed: number
  shaky: number
  risk: number
  marked: number
}

interface Props {
  isPhone: boolean
  // Scrolled phone: the title and stage tabs above go (review.css); the row itself stays.
  collapsed?: boolean
  filter: LineFilter
  counts: FilterCounts | null
  // Lines flagged "Source text looks off"; the item opens their list.
  suspectCount: number
  suspectOpen: boolean
  onToggleSuspect: () => void
  onFilter: (f: LineFilter) => void
  search: string
  searchRef: RefObject<HTMLInputElement | null>
  onSearch: (v: string) => void
  resultCount: number | null
  resultMore: boolean
  onLoadMore: () => void
  page: number
  pages: number
  showPager: boolean
  onPage: (p: number) => void
  onGoTo: (n: number) => void
  replaceOpen: boolean
  onToggleReplace: () => void
  onKeys: () => void
  compact: boolean
  onCompact: (v: boolean) => void
  // More's own items from the panel: Select all shown, and where the player puts its group (null: no player).
  selectAll?: ((close: () => void) => ReactNode) | null
  playerMenuRef?: ((el: HTMLElement | null) => void) | null
  // A phone has no room for the transport row's Jump to and Waveform, so its More sheet carries them.
  phoneJumpTo?: ((close: () => void) => ReactNode) | null
  phoneWave?: ((close: () => void) => ReactNode) | null
  // The tools are folded at the end of a phone's page, so its More sheet starts with the way to them.
  onOpenTools?: () => void
  // Simple's switch between the check queue and every line, on a row of its own above the chips.
  lead?: ReactNode
  // The check queue: only that switch; the filters, search and More are under All.
  bare?: boolean
  // Each new value is a press of the header's Search: show the search box, open behind its toggle on a phone, and focus it.
  searchAsk?: number
}

// Simple's Need a look switch already is the risk list, so its filter is left out there.
// The first four are chips while they fit; the rest are listed under More filters, and only for a title that has lines
// they would list.
const PRIMARY: LineFilter[] = ['all', 'flagged', 'untranslated', 'unreviewed']
const SECONDARY: LineFilter[] = ['shaky', 'risk', 'marked']
const FULL: Record<LineFilter, string> = {
  all: 'All lines', flagged: 'Flagged', untranslated: 'Untranslated', unreviewed: 'Not checked', shaky: 'Unsure first', risk: 'Need a look (riskiest first)', marked: 'Marked',
}
// Lists (More filters, a phone's sheet) have the room to name a filter in full, but not the explanation in brackets.
const MENU_LABEL: Record<LineFilter, string> = { ...FULL, risk: 'Need a look' }

const countOf = (counts: FilterCounts | null, f: LineFilter): number | null => (!counts ? null : f === 'all' ? counts.all : counts[f])
// The search box's width before a chip gives way (review.css).
const SEARCH_MIN_REM = 8
const REPLACE_NAME = 'Find and replace'
const REPLACE_SHORT = 'Replace'
const listLabel = (f: LineFilter, count: number | null) => (count === null ? MENU_LABEL[f] : `${MENU_LABEL[f]} ${count}`)

// A number you can type into: Enter or leaving the box jumps (clamped to 1..max), Escape puts the old value back.
export function JumpInput({ value, max, label, describedBy, placeholder, className, onJump }: {
  value: string
  max: number
  label: string
  describedBy?: string
  placeholder?: string
  className: string
  onJump: (n: number) => void
}) {
  const [draft, setDraft] = useState<string | null>(null)
  // blur() inside the Escape handler runs onBlur with the stale draft; this stops it from jumping.
  const cancelled = useRef(false)
  const commit = () => {
    if (cancelled.current) {
      cancelled.current = false
      return
    }
    if (draft === null) return
    const n = parseJump(draft, max)
    setDraft(null)
    if (n !== null && String(n) !== value) onJump(n)
  }
  const shown = draft ?? value
  return (
    <input
      className={className}
      type="text"
      inputMode="numeric"
      autoComplete="off"
      enterKeyHint="go"
      aria-label={label}
      aria-describedby={describedBy}
      placeholder={placeholder}
      value={shown}
      style={{ width: `${Math.max(String(max).length, 1) + 0.5}ch` }}
      onFocus={(e) => e.currentTarget.select()}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === 'Enter') {
          e.preventDefault()
          commit()
        } else if (e.key === 'Escape') {
          e.preventDefault()
          cancelled.current = draft !== null
          setDraft(null)
          e.currentTarget.blur()
        }
      }}
    />
  )
}

export function SearchCount({ count, more, onLoadMore }: { count: number; more: boolean; onLoadMore: () => void }) {
  return (
    <>
      <span className="muted review-count" role="status" data-testid="search-count">
        {more ? `First ${count} matches shown; there may be more.` : `${count} match${count === 1 ? '' : 'es'}`}
      </span>
      {more && <button type="button" className={buttonClass('ghost', 'sm')} onClick={onLoadMore}>Load more matches</button>}
    </>
  )
}

export function Pager({ page, pages, onPage, labelled }: { page: number; pages: number; onPage: (p: number) => void; labelled?: boolean }) {
  const totalId = useId()
  return (
    <span className="review-pager" role="group" aria-label="Pages">
      <button type="button" aria-label="Previous page" title="Previous page ([)" disabled={page <= 1} onClick={() => onPage(page - 1)}>
        ‹
      </button>
      <span data-testid={labelled ? 'page-label' : undefined} className="review-page-label">
        <JumpInput className="review-page-input" label="Page number" describedBy={totalId} value={String(page)} max={pages} onJump={onPage} />
        <span className="review-page-total" aria-hidden="true">/{pages}</span>
        <span id={totalId} className="sr-only">of {pages}. Type a number and press Enter to jump.</span>
      </span>
      <button type="button" aria-label="Next page" title="Next page (])" disabled={page >= pages} onClick={() => onPage(page + 1)}>
        ›
      </button>
    </span>
  )
}

// Which filters a toolbar offers: the four, then a further one while it has lines or is the one showing.
function offered(filter: LineFilter, counts: FilterCounts | null, simple: boolean): LineFilter[] {
  return [...PRIMARY, ...SECONDARY.filter((f) => f === filter || (!(simple && f === 'risk') && (countOf(counts, f) ?? 0) > 0))]
}

/**
 * How many chips fit the row: what the row's other controls leave (the search box at its smallest) against each chip's
 * width, drawn once off screen. The active filter is always a chip, in place of the last one that fits if need be.
 * Find and replace comes before the further chips: it shows the first of its labels that fits beside the active chip, or
 * none (null). The window's width does not say which: at 1100px the tools take a column and the row gets narrower.
 * Measured again whenever the row or a chip changes size, so Larger text and a new count are followed.
 */
function useRowFit(candidates: LineFilter[], active: LineFilter, reserveMenu: boolean) {
  const area = useRef<HTMLDivElement>(null)
  const measure = useRef<HTMLDivElement>(null)
  const [fit, setFit] = useState<number>(candidates.length)
  const [replaceLabel, setReplaceLabel] = useState<string | null>(null)
  // After every render: the row's other controls come and go (the pager while searching), and a render that changes
  // nothing for the row sets the same values, which React drops.
  useLayoutEffect(() => {
    const a = area.current
    const m = measure.current
    const row = a?.parentElement
    if (!a || !m || !row) return
    const run = () => {
      const chips = [...m.querySelectorAll<HTMLElement>('[data-chip]')]
      const more = m.querySelector<HTMLElement>('[data-more]')
      const gap = parseFloat(getComputedStyle(row).columnGap) || 0
      const chipGap = parseFloat(getComputedStyle(a).columnGap) || 0
      const width = (f: LineFilter) => chips.find((c) => c.dataset.chip === f)?.offsetWidth ?? 0
      // Everything else in the row at its present width, but the search box at its smallest, and More filters and Find
      // and replace left out (they change with the answer); the chips get the rest.
      let others = 0
      let items = 0
      for (const el of row.children as HTMLCollectionOf<HTMLElement>) {
        if (el === a || el.matches('.review-filter-menu, .review-replace-toggle')) continue
        items += 1
        others += el.classList.contains('review-search') ? SEARCH_MIN_REM * (parseFloat(getComputedStyle(document.documentElement).fontSize) || 16) : el.offsetWidth
      }
      const style = getComputedStyle(row)
      let avail = row.clientWidth - (parseFloat(style.paddingLeft) || 0) - (parseFloat(style.paddingRight) || 0) - others - items * gap
      const spare = avail - width(active) - (more?.offsetWidth ?? 0) - gap
      const label = [...m.querySelectorAll<HTMLElement>('[data-replace]')].find((el) => el.offsetWidth + gap <= spare)
      if (label) avail -= label.offsetWidth + gap
      setReplaceLabel(label?.textContent ?? null)
      const fits = (n: number, menu: boolean) => {
        let used = menu ? (more?.offsetWidth ?? 0) + gap : 0
        for (let i = 0; i < n; i += 1) used += width(candidates[i]) + (i ? chipGap : 0)
        return used <= avail
      }
      const count = (menu: boolean) => {
        let n = 0
        while (n < candidates.length && fits(n + 1, menu)) n += 1
        return n
      }
      const all = count(reserveMenu)
      setFit(all === candidates.length ? all : count(true))
    }
    run()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(run)
    ro.observe(row)
    ro.observe(m)
    for (const el of row.children) if (el !== a) ro.observe(el)
    return () => ro.disconnect()
  })
  const shown = candidates.slice(0, Math.max(fit, 1))
  if (!shown.includes(active)) shown[shown.length - 1] = active
  return { area, measure, shown, replaceLabel }
}

function GoToLine({ onGoTo }: { onGoTo: (n: number) => void }) {
  const [goTo, setGoTo] = useState('')
  return (
    <form
      className="review-goto"
      onSubmit={(e) => {
        e.preventDefault()
        const n = Number(goTo)
        if (goTo.trim() !== '' && Number.isInteger(n)) onGoTo(n)
      }}
    >
      <label>
        <span>Go to line #</span>
        <input inputMode="numeric" aria-label="Go to line number" enterKeyHint="go" value={goTo} onChange={(e) => setGoTo(e.target.value)} />
      </label>
    </form>
  )
}

// Search within this title's lines, not the header's search everywhere.
const SearchIcon = () => (
  <svg {...iconProps(20)}>
    <circle cx="10.5" cy="10.5" r="6.5" />
    <line x1="15.5" y1="15.5" x2="21" y2="21" />
  </svg>
)

// The sticky Review toolbar, one row that never wraps: the filters (chips while they fit, the rest under More filters),
// search as you type, Find and replace, the pager and More (the tools used less often, and the player's own); a search
// adds its count under the row, because beside the box it pushed More off the row's end. A phone has the filters
// behind one button and More as sheets. The player strip and Jump to are the row under it, which scrolls away.
export function ReviewToolbar({ searchRef, ...p }: Props) {
  const simple = useSimple()
  const [searchOpen, setSearchOpen] = useState(false)
  const [moreOpen, setMoreOpen] = useState(false)
  const countsHelpId = useId()
  const [filtersOpen, setFiltersOpen] = useState(false)
  const showSearch = !p.isPhone || searchOpen || p.search !== ''
  // The box is not drawn until the list shows All, which a press of Search asks for first; so the focus waits for it.
  const ask = p.searchAsk ?? 0
  const [askSeen, setAskSeen] = useState(ask)
  if (ask !== askSeen) {
    setAskSeen(ask)
    if (p.isPhone) setSearchOpen(true)
  }
  const askFocused = useRef(ask)
  useEffect(() => {
    if (askFocused.current === ask || !searchRef.current) return
    askFocused.current = ask
    searchRef.current.focus()
  })

  const filters = offered(p.filter, p.counts, simple)
  // Simple's tools leave Coverage out, so its number is not on screen to explain.
  const countsHelpTip = (
    <HelpTip label="What the counts mean" id={countsHelpId} className="review-counts-help">
      {countsHelp(filters, !simple)}
    </HelpTip>
  )
  const chipCandidates = [...PRIMARY, ...(PRIMARY.includes(p.filter) ? [] : [p.filter])]
  const needsMenu = filters.length > PRIMARY.length || p.suspectCount > 0
  const fit = useRowFit(chipCandidates, p.filter, needsMenu)
  const inMenu = filters.filter((f) => !fit.shown.includes(f))
  // Beside the tools it has its whole name where that fits; under More on a phone, in Simple, and in a row too narrow for either.
  const wide = useMediaQuery(TOOLS_BESIDE_LINES)
  const replaceLabels = simple ? [] : wide ? [REPLACE_NAME, REPLACE_SHORT] : [REPLACE_SHORT]
  const replaceLabel = p.isPhone || simple ? null : fit.replaceLabel

  const radio = (f: LineFilter, name: string) => {
    const count = countOf(p.counts, f)
    return (
      <input
        type="radio"
        aria-label={count === null ? FULL[f] : `${FULL[f]} ${count}`}
        name={name}
        value={f}
        checked={p.filter === f}
        onChange={() => p.onFilter(f)}
      />
    )
  }
  // In a list that closes on a pick, the arrow keys only move the choice: applying one would close the list, and in
  // More filters would move that filter out into a chip. Enter, Apply or a pointer press applies it.
  const [browsed, setBrowsed] = useState<LineFilter | null>(null)
  const byKeys = useRef(false)
  const pickList = (list: LineFilter[], name: string, className: string, rowClass: string, label: string, close: () => void) => {
    const apply = (f: LineFilter) => {
      setBrowsed(null)
      p.onFilter(f)
      close()
    }
    return (
      <div
        className={className}
        role="radiogroup"
        aria-label={label}
        onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) setBrowsed(null) }}
      >
        {list.map((f) => {
          const count = countOf(p.counts, f)
          return (
            <label
              key={f}
              className={rowClass}
              onPointerDown={() => { byKeys.current = false }}
              // A press on the filter already chosen fires no change, and should still close the list.
              onClick={() => { if (f === p.filter && !byKeys.current) close() }}
            >
              <input
                type="radio"
                aria-label={count === null ? FULL[f] : `${FULL[f]} ${count}`}
                name={name}
                value={f}
                checked={(browsed ?? p.filter) === f}
                onKeyDown={(e) => {
                  byKeys.current = e.key.startsWith('Arrow')
                  if (e.key !== 'Enter') return
                  e.preventDefault()
                  apply(f)
                }}
                onKeyUp={() => { byKeys.current = false }}
                onChange={() => {
                  if (byKeys.current) setBrowsed(f === p.filter ? null : f)
                  else apply(f)
                }}
              />
              <span aria-hidden="true">{listLabel(f, count)}</span>
            </label>
          )
        })}
        {browsed && <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => apply(browsed)}>Apply</button>}
      </div>
    )
  }
  const suspectItem = (after?: () => void) => p.suspectCount > 0 && (
    <button type="button" className={buttonClass('ghost', 'sm', 'review-suspect-item')} aria-expanded={p.suspectOpen} title="Transcription may be wrong"
            onClick={() => {
              p.onToggleSuspect()
              after?.()
            }}>
      Check source {p.suspectCount}
    </button>
  )

  const chips = (
    <div className="review-chips" role="radiogroup" aria-label="Show" ref={fit.area}>
      {fit.shown.map((f) => (
        <label key={f} className="review-chip">
          {radio(f, 'review-filter')}
          <span aria-hidden="true">{chipLabel(f, countOf(p.counts, f))}</span>
        </label>
      ))}
      <div className="review-chips-measure" ref={fit.measure} aria-hidden="true">
        {chipCandidates.map((f) => (
          <span key={f} className="review-chip" data-chip={f}><span>{chipLabel(f, countOf(p.counts, f))}</span></span>
        ))}
        <span className="row-menu review-filter-menu" data-more=""><span className="review-menu-summary">More filters ▾</span></span>
        {replaceLabels.map((label) => <span key={label} className={buttonClass('ghost', 'sm')} data-replace="">{label}</span>)}
      </div>
    </div>
  )
  const moreFilters = (inMenu.length > 0 || p.suspectCount > 0) && (
    <RowMenu label="More filters" className="review-filter-menu" summary={<span className="review-menu-summary">More filters <span aria-hidden="true">▾</span></span>}>
      {(close) => (
        <>
          {inMenu.length > 0 && pickList(inMenu, 'review-filter-more', 'review-menu-group', 'review-menu-radio', 'More filters', close)}
          {suspectItem(close)}
        </>
      )}
    </RowMenu>
  )

  const closeSearch = () => {
    setSearchOpen(false)
    p.onSearch('')
  }
  const searchBox = (
    <div className="review-search" role="search">
      <input
        ref={searchRef}
        type="search"
        autoFocus={p.isPhone && searchOpen}
        aria-label="Search lines"
        // Short, so it still fits the box when the chips take most of the row; the title says what it searches.
        placeholder="Search lines"
        title="Search the source or the translation"
        value={p.search}
        onChange={(e) => p.onSearch(e.target.value)}
        onKeyDown={(e) => {
          if (e.key !== 'Escape') return
          if (p.search) {
            e.preventDefault()
            p.onSearch('')
          } else if (p.isPhone) {
            e.preventDefault()
            setSearchOpen(false)
          }
        }}
      />
      {p.search ? (
        <button type="button" className="review-clear" aria-label="Clear search" onClick={() => p.onSearch('')}>
          ×
        </button>
      ) : p.isPhone && (
        <button type="button" className="review-clear" aria-label="Close search" onClick={closeSearch}>
          ×
        </button>
      )}
    </div>
  )
  const count =
    p.resultCount !== null ? <SearchCount count={p.resultCount} more={p.resultMore} onLoadMore={p.onLoadMore} /> : null

  const replaceButton = replaceLabel && (
    <button type="button" className={buttonClass('ghost', 'sm', 'review-replace-toggle')} aria-label={REPLACE_NAME} title={`${REPLACE_NAME} (H)`}
            aria-keyshortcuts="H" aria-expanded={p.replaceOpen} aria-controls={REPLACE_PANEL_ID} onClick={p.onToggleReplace}>
      {replaceLabel}
    </button>
  )
  const tools = (close: () => void) => (
    <div className="review-menu-group" role="group" aria-label="Tools">
      {!replaceLabel && (
        <button type="button" className={buttonClass('ghost', 'sm')} aria-expanded={p.replaceOpen} aria-controls={REPLACE_PANEL_ID}
                onClick={() => {
                  p.onToggleReplace()
                  close()
                }}>
          {REPLACE_NAME}…
        </button>
      )}
      {!simple && (
        <button type="button" className={buttonClass('ghost', 'sm')} aria-pressed={p.compact} onClick={() => p.onCompact(!p.compact)}>
          Compact rows
        </button>
      )}
      {!simple && <GoToLine onGoTo={(n) => {
        p.onGoTo(n)
        close()
      }} />}
      {!simple && (
        <button type="button" className={buttonClass('ghost', 'sm')} aria-haspopup="dialog"
                onClick={() => {
                  close()
                  p.onKeys()
                }}>
          Shortcuts
        </button>
      )}
      {p.selectAll?.(close)}
    </div>
  )
  const playerHost = p.playerMenuRef && <div className="review-menu-player" ref={p.playerMenuRef} />

  const leadRow = p.lead && <div className={p.isPhone ? 'review-toolbar-row review-queue-row' : 'review-queue-row is-wide'}>{p.lead}</div>
  const pager = p.showPager && <Pager page={p.page} pages={p.pages} onPage={p.onPage} labelled />

  // The box stays mounted, empty and unshown, in the check queue, because the place-keeping code measures it.
  if (p.isPhone) {
    const closeMore = () => setMoreOpen(false)
    const current = countOf(p.counts, p.filter)
    return (
      <>
      <div className={['review-toolbar', p.collapsed && 'is-collapsed', p.bare && 'is-bare'].filter(Boolean).join(' ')}>
        {leadRow}
        {!p.bare && <div className="review-toolbar-row review-row-a">
          {showSearch ? searchBox : (
            <>
              <button type="button" className={buttonClass('secondary', 'sm', 'review-filter-button')} aria-haspopup="dialog"
                      aria-label={`Show: ${chipLabel(p.filter, current)}`} onClick={() => setFiltersOpen(true)}>
                {chipLabel(p.filter, current)} <span className="review-filter-caret" aria-hidden="true">▾</span>
              </button>
              <button type="button" className="review-search-toggle" aria-label="Search lines" onClick={() => setSearchOpen(true)}>
                <SearchIcon />
              </button>
            </>
          )}
          {pager}
          <button type="button" className={buttonClass('ghost', 'sm', 'review-more-toggle')} aria-haspopup="dialog" onClick={() => setMoreOpen(true)}>
            More
          </button>
        </div>}
      </div>
      {!p.bare && count && <div className="review-search-count">{count}</div>}
      <Sheet open={filtersOpen} title="Show" onClose={() => setFiltersOpen(false)}>
        {countsHelpTip}
        {pickList(filters, 'review-filter-sheet', 'review-sheet-list', 'review-sheet-radio', 'Show', () => setFiltersOpen(false))}
        {suspectItem(() => setFiltersOpen(false))}
      </Sheet>
      <Sheet open={moreOpen} title="More" onClose={closeMore}>
        <div className="review-more-sheet">
          {p.onOpenTools && (
            <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => {
              closeMore()
              p.onOpenTools?.()
            }}>
              Checks and tools
            </button>
          )}
          {(playerHost || p.phoneWave) && (
            <section aria-label="Player" ref={(el) => {
              // The sheet is modal: Pop out's floating player, or the line a Seek goes to, would sit under it. A switch
              // or a typed time keeps it open, for the next change. A DOM listener, because the player portals its items
              // in here and React sends their clicks up the player's own tree instead; it closes after the press is
              // handled, since this listener runs first and a sheet closed now takes the pressed button with it.
              if (!el) return
              const onClick = (e: MouseEvent) => {
                if ((e.target as HTMLElement).closest('button[type="button"]:not([role="switch"])')) setTimeout(closeMore)
              }
              el.addEventListener('click', onClick)
              return () => el.removeEventListener('click', onClick)
            }}>
              <h3 aria-hidden="true">Player</h3>
              {playerHost}
              {p.phoneWave?.(closeMore)}
            </section>
          )}
          {p.phoneJumpTo && (
            <section aria-label="Jump to">
              <h3 aria-hidden="true">Jump to</h3>
              {p.phoneJumpTo(closeMore)}
            </section>
          )}
          <section aria-label="Tools">
            <h3 aria-hidden="true">Tools</h3>
            {tools(closeMore)}
          </section>
        </div>
      </Sheet>
      </>
    )
  }

  return (
    <>
    {leadRow}
    <div className={['review-toolbar', p.bare && 'is-bare'].filter(Boolean).join(' ')}>
      {!p.bare && <div className="review-toolbar-row review-row-a">
        {chips}
        {moreFilters}
        {countsHelpTip}
        {searchBox}
        {replaceButton}
        {pager}
        <RowMenu label="More" className="review-more-menu" summary={<span className="review-menu-summary">More <span aria-hidden="true">▾</span></span>}>
          {(close) => (
            <>
              {tools(close)}
              {playerHost}
            </>
          )}
        </RowMenu>
      </div>}
      {!p.bare && count && <div className="review-toolbar-row review-search-count">{count}</div>}
    </div>
    </>
  )
}
