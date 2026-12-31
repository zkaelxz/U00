/*
 * Section: a collapsible group of settings or records, built on <details>.
 *
 *   <Section storageKey="translate.advanced" title="Advanced"
 *            summary="batch 20 · context 6/3 · no cost cap" count={3}>
 *     ...body...
 *   </Section>
 *
 * Props
 *   title        heading text (required)
 *   summary      one line showing the CURRENT values; visible only while closed
 *   count        optional number shown as a badge next to the title
 *   defaultOpen  initial state when nothing is remembered (default false)
 *   storageKey   remember open/closed per viewer under localStorage
 *                "baihe.section.<storageKey>"; omit to not remember
 *   openSignal   optional number; each time it changes the section opens (lets a
 *                button elsewhere reveal it), without taking control of the state.
 *                A value above 0 at mount opens it too.
 *   expandSignal / closeSignal
 *                optional numbers for "Expand all" / "Collapse all" buttons: each time one changes
 *                the section opens / closes, and unlike openSignal the new state is remembered
 *                (storageKey) as if the viewer had toggled it
 *   forceOpen    shows the section open while true (a search hit) and leaves the remembered state alone
 *   group        optional accordion id: sections on a page sharing a group are
 *                exclusive. Opening one (by hand, openSignal or defaultOpen after
 *                mount) closes the others in the group; closing is always allowed.
 *                Bodies stay mounted (it is still a <details>), so form state
 *                survives. The remembered state of the ones closed this way is
 *                written too, so only the last opened one is remembered open.
 *   keepFold     stays a fold inside a FlatPaneContext too: for a long list or log most viewers never open
 *   onToggle     optional; called with the new open state when the viewer
 *                opens or closes it (e.g. to load the body on first open)
 *   children     the body
 *
 * Inside a FlatPaneContext (a page that shows one pane at a time, Diagnostics) a Section is a plain heading and
 * its body, always shown: the pane is the fold, so opening a second level would only add a click.
 *
 * localStorage may throw or be missing (private window, blocked site data);
 * every access is wrapped, and the section then just uses defaultOpen.
 */
import { useContext, useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { capFirst } from '../labels'
import { FlatPaneContext } from './flatPane'
import { announceOpen, joinGroup } from './sectionGroup'
import { readSectionOpen, writeSectionOpen } from './sectionStorage'
import { browserStorage } from '../hooks/usePersistedState'

type SectionProps = {
  title: string
  summary?: string
  count?: number
  defaultOpen?: boolean
  storageKey?: string
  onToggle?: (open: boolean) => void
  openSignal?: number
  expandSignal?: number
  closeSignal?: number
  forceOpen?: boolean
  group?: string
  keepFold?: boolean
  // A small control beside the heading of a flat section (a fold has no room for it).
  headAction?: ReactNode
  children: ReactNode
}

export function Section(props: SectionProps) {
  const flat = useContext(FlatPaneContext)
  if (flat && !props.keepFold) return <FlatSection {...props} />
  return <FoldSection {...props} />
}

// Not a labelled region: the cards inside already name theirs, and a second region of the same name would be noise.
function FlatSection({ title, summary, count, headAction, children }: SectionProps) {
  return (
    <div className="section section-flat">
      <div className="section-flat-head">
        {/* A deep link focuses the heading, as it focused the fold's summary. */}
        <h2 className="section-title" tabIndex={-1}>{title}</h2>
        {count !== undefined && <span className="badge section-count">{count}</span>}
        {/* The one-line state a closed fold showed; a long pane is easier to scan with it. */}
        {summary && <span className="section-summary">{capFirst(summary)}</span>}
        {headAction}
      </div>
      <div className="section-body">{children}</div>
    </div>
  )
}

function FoldSection({ title, summary, count, defaultOpen = false, storageKey, onToggle, openSignal, expandSignal, closeSignal, forceOpen, group, children }: SectionProps) {
  // A signal already raised when the section mounts (a deep link to a card that renders once its data
  // loads) still opens it; the section would otherwise miss the change.
  const [open, setOpen] = useState(() =>
    (openSignal ?? 0) > 0 || (storageKey ? readSectionOpen(browserStorage(), storageKey, defaultOpen) : defaultOpen),
  )

  const id = useId()
  // The group's close callback outlives renders; it reads the latest `open` through this ref so the
  // subscription below does not re-run on every toggle.
  const openRef = useRef(open)
  useEffect(() => {
    openRef.current = open
  }, [open])
  const mounted = useRef(false)
  // Announce each open after the first render so the others in the group close.
  useEffect(() => {
    if (!mounted.current) {
      mounted.current = true
      return
    }
    if (open && group) announceOpen(group, id)
  }, [open, group, id])
  useEffect(() => {
    if (!group) return
    return joinGroup(group, id, () => {
      if (!openRef.current) return
      setOpen(false)
      if (storageKey) writeSectionOpen(browserStorage(), storageKey, false)
    })
  }, [group, id, storageKey])

  const [seenSignal, setSeenSignal] = useState(openSignal)
  if (seenSignal !== openSignal) {
    setSeenSignal(openSignal)
    if (!open) setOpen(true)
  }

  const [seenExpand, setSeenExpand] = useState(expandSignal)
  if (seenExpand !== expandSignal) {
    setSeenExpand(expandSignal)
    if (!open) {
      setOpen(true)
      if (storageKey) writeSectionOpen(browserStorage(), storageKey, true)
    }
  }
  const [seenClose, setSeenClose] = useState(closeSignal)
  if (seenClose !== closeSignal) {
    setSeenClose(closeSignal)
    if (open) {
      setOpen(false)
      if (storageKey) writeSectionOpen(browserStorage(), storageKey, false)
    }
  }

  const shownOpen = open || !!forceOpen
  return (
    <details
      className="section"
      open={shownOpen}
      onToggle={(e) => {
        const next = e.currentTarget.open
        if (forceOpen && !next) return
        // React sets the `open` attribute itself and the browser then fires `toggle`; ignore that echo so
        // storage and onToggle only see toggles made by the viewer.
        if (next === shownOpen) return
        setOpen(next)
        if (storageKey) writeSectionOpen(browserStorage(), storageKey, next)
        onToggle?.(next)
      }}
    >
      <summary>
        <h2 className="section-title">{title}</h2>
        {count !== undefined && <span className="badge section-count">{count}</span>}
        {!shownOpen && summary && <span className="section-summary">{capFirst(summary)}</span>}
      </summary>
      <div className="section-body">{children}</div>
    </details>
  )
}
