/** The Following header buttons: Search and the Filter / Sort / Display sheet. */
import { useState } from 'react'

import { Sheet } from '../../components/Sheet'
import { Tabs } from '../../components/Tabs'
import { tabButtonId, tabPanelId } from '../../components/tabIds'
import { buttonClass } from '../../components/uiClasses'
import { MODES, SORTS, type FollowMode, type FollowSort, type FollowView } from './followView'

type Part = 'filter' | 'sort' | 'display'
const TABS: { id: Part; label: string }[] = [
  { id: 'filter', label: 'Filter' },
  { id: 'sort', label: 'Sort' },
  { id: 'display', label: 'Display' },
]

export function FollowControls({ view, onView, searching, onSearching }: {
  view: FollowView
  onView: (next: FollowView) => void
  searching: boolean
  onSearching: (on: boolean) => void
}) {
  const [open, setOpen] = useState(false)
  const [part, setPart] = useState<Part>('filter')
  const set = (change: Partial<FollowView>) => onView({ ...view, ...change })
  // Tapping the chosen sort again turns it around; a new one starts the way that reads naturally.
  const pickSort = (id: FollowSort) => {
    if (id === view.sort && id !== 'random') set({ desc: !view.desc })
    else if (id === 'random') set({ sort: id, seed: view.seed + 1 })
    else set({ sort: id, desc: id !== 'alpha' })
  }
  return (
    <>
      <button type="button" className={buttonClass('secondary')} aria-label="Search" aria-pressed={searching} onClick={() => onSearching(!searching)}>⌕</button>
      <button type="button" className={buttonClass('secondary')} aria-label="Filter, sort and display" onClick={() => setOpen(true)}>☰</button>
      <Sheet open={open} title="Tracked series view" onClose={() => setOpen(false)}>
        <Tabs label="Tracked series view" idPrefix="following-view" tabs={TABS} active={part} onSelect={setPart} />
        <div id={tabPanelId('following-view', part)} role="tabpanel" aria-labelledby={tabButtonId('following-view', part)} className="following-view-panel">
          {part === 'filter' && (
            <>
              <label className="check"><input type="checkbox" checked={view.onlyUnread} onChange={(e) => set({ onlyUnread: e.target.checked })} /> Unread</label>
              <label className="check"><input type="checkbox" checked={view.onlyStarted} onChange={(e) => set({ onlyStarted: e.target.checked })} /> Started</label>
            </>
          )}
          {part === 'sort' && (
            <div role="group" aria-label="Sort by">
              {SORTS.map((s) => (
                <button key={s.id} type="button" className="following-sort-row" aria-pressed={view.sort === s.id} onClick={() => pickSort(s.id)}>
                  <span aria-hidden="true">{view.sort === s.id && s.id !== 'random' ? (view.desc ? '↓' : '↑') : ''}</span>
                  {s.label}
                </button>
              ))}
            </div>
          )}
          {part === 'display' && (
            <>
              <div role="group" aria-label="Display mode" className="following-chips">
                {MODES.map((m) => (
                  <button key={m.id} type="button" className={buttonClass(view.mode === m.id ? 'primary' : 'secondary', 'sm')} aria-pressed={view.mode === m.id} onClick={() => set({ mode: m.id as FollowMode })}>{m.label}</button>
                ))}
              </div>
              <div role="group" aria-label="Items per row" className="following-chips">
                {([0, 2, 3, 4] as const).map((n) => (
                  <button key={n} type="button" className={buttonClass(view.cols === n ? 'primary' : 'secondary', 'sm')} aria-pressed={view.cols === n} onClick={() => set({ cols: n })}>{n === 0 ? 'Automatic' : `${n} per row`}</button>
                ))}
              </div>
              <label className="check"><input type="checkbox" checked={view.showUnread} onChange={(e) => set({ showUnread: e.target.checked })} /> Unread chapters</label>
              <label className="check"><input type="checkbox" checked={view.showContinue} onChange={(e) => set({ showContinue: e.target.checked })} /> Continue reading button</label>
            </>
          )}
        </div>
      </Sheet>
    </>
  )
}
