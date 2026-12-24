/*
 * "/" and "?" outside the Review editor: "/" focuses the page's search box, or opens quick search where it has none;
 * "?" opens the list of keys. Review keeps its own "/" and "?" (it has a search box and a longer list), so it is
 * left alone here rather than having two listeners answer one key; other title stages use this list.
 */
import { useEffect, useState } from 'react'

import { useShortcut } from '../hooks/useShortcut'
import { Sheet } from '../components/Sheet'
import { REVIEW_EDITING_KEYS, REVIEW_KEYS } from '../pages/workspace/stages/review/reviewKeys'
import type { Route } from '../router'
import { globalShortcut, PALETTE_LABEL, PALETTE_OPEN_EVENT } from './palette'
import { SHORTCUT_HELP_EVENT } from './shortcutHelp'
import './palette.css'

const PAGE_KEYS: [string, string][] = [
  ['Ctrl/⌘+K', PALETTE_LABEL],
  ['/', 'Search this page, or everything where the page has no search box'],
  ['Shift+click or Shift+Space (while selecting)', 'Select every title in between'],
  ['?', 'This list'],
]

const COMIC_KEYS: [string, string][] = [
  ['← / →', 'Previous / next page'],
  ['Home / End', 'First / last page'],
  ['+ / − / 0', 'Zoom in / out / reset'],
  ['Space / Shift+Space', 'Next / previous page (paged mode)'],
]

const WATCH_KEYS: [string, string][] = [
  ['Space or Alt+Space', 'Play or pause'],
  ['← / →', 'Back / forward 5 seconds (Shift: 1 second)'],
  ['F', 'Full screen (video, with the picture focused)'],
  ['↑ / ↓', 'Previous / next line'],
  ['L', 'Loop line on or off'],
  ['E', 'Fix the line being spoken'],
  ['Ctrl/⌘+Enter', 'Save and play'],
  ['Esc', 'Cancel the fix'],
]

function focusPageSearch(): boolean {
  const boxes = document.querySelectorAll<HTMLInputElement>('#main-content :is(input[type="search"], [data-page-search]):not([disabled])')
  // A tab that is not shown has no layout box.
  const box = [...boxes].find((el) => el.getClientRects().length > 0)
  box?.focus()
  return !!box
}

export function GlobalShortcuts({ route }: { route: Route }) {
  const [open, setOpen] = useState(false)
  useEffect(() => {
    const show = () => setOpen(true)
    window.addEventListener(SHORTCUT_HELP_EVENT, show)
    return () => window.removeEventListener(SHORTCUT_HELP_EVENT, show)
  }, [])
  useShortcut((combo, { inText }) => {
    // The same guard as the other lists: typing in a field, or a dialog (the palette, a sheet) on top.
    if (inText || document.querySelector('dialog[open]')) return false
    const action = globalShortcut(combo, route)
    if (action === 'sheet') {
      setOpen(true)
      return true
    }
    if (!action) return false
    // A search page whose box is folded away or not drawn yet still gets a search.
    if (action === 'palette' || !focusPageSearch()) window.dispatchEvent(new Event(PALETTE_OPEN_EVENT))
    return true
  })
  return (
    <Sheet open={open} title="Keyboard shortcuts" onClose={() => setOpen(false)}>
      <KeyList keys={PAGE_KEYS} />
      <h3>On the Watch page</h3>
      <KeyList keys={WATCH_KEYS} />
      <h3>In the comic reader</h3>
      <KeyList keys={COMIC_KEYS} />
      <h3>In Review</h3>
      <KeyList keys={REVIEW_KEYS} />
      <h3>While editing a line</h3>
      <KeyList keys={REVIEW_EDITING_KEYS} />
    </Sheet>
  )
}

function KeyList({ keys }: { keys: [string, string][] }) {
  return (
    <dl className="shortcuts-list">
      {keys.map(([k, v]) => (
        <div key={k}>
          <dt><kbd>{k}</kbd></dt>
          <dd>{v}</dd>
        </div>
      ))}
    </dl>
  )
}
