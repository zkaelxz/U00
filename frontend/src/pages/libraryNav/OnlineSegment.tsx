/** The Online switch (Following | Browse | History): the two pages for series you read on sites rather than keep in the Library. */
import { routeHref, type Route } from '../../router'
import './library-segment.css'

type Part = 'following' | 'browse' | 'history'

const PARTS: { id: Part; label: string; route: Route }[] = [
  { id: 'following', label: 'Following', route: { name: 'following' } },
  { id: 'browse', label: 'Browse', route: { name: 'sources' } },
  { id: 'history', label: 'History', route: { name: 'online-history' } },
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
