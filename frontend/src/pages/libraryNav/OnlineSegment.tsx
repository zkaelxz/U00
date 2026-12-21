/** The Online switch (Browse | Tracked series | Updates | Recently read): the pages for series you read on sites rather than keep in the Library. */
import { PAGE_NAMES } from '../../nav/navItems'
import { routeHref, type Route } from '../../router'
import './library-segment.css'

type Part = 'following' | 'browse' | 'updates' | 'history'

const PARTS: { id: Part; label: string; route: Route }[] = [
  { id: 'browse', label: PAGE_NAMES.browse, route: { name: 'sources' } },
  { id: 'following', label: PAGE_NAMES.tracked, route: { name: 'following' } },
  { id: 'updates', label: PAGE_NAMES.updates, route: { name: 'updates' } },
  { id: 'history', label: PAGE_NAMES.recent, route: { name: 'online-history' } },
]

export function OnlineSegment({ current }: { current: Part }) {
  return (
    <nav className="segmented library-segment" aria-label="Online sections">
      {PARTS.map((p) => (
        <a key={p.id} href={routeHref(p.route)} className={p.id === current ? 'on' : undefined} aria-current={p.id === current ? 'page' : undefined}>{p.label}</a>
      ))}
    </nav>
  )
}
