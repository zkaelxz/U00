/** The Library | Updates | History switch: the pages are about titles you already have, so they share one place instead of each taking a sidebar entry. */
import { featureOn } from '../../api/features'
import { useFeatures } from '../../hooks/useFeatures'
import { PAGE_NAMES } from '../../nav/navItems'
import { routeHref, type Route } from '../../router'
import './library-segment.css'

type Part = 'library' | 'updates' | 'history'

const PARTS: { id: Part; label: string; route: Route }[] = [
  { id: 'library', label: PAGE_NAMES.library, route: { name: 'library' } },
  { id: 'updates', label: PAGE_NAMES.updates, route: { name: 'updates' } },
  { id: 'history', label: PAGE_NAMES.history, route: { name: 'history' } },
]

export function LibrarySegment({ current }: { current: Part }) {
  const sourcesOn = featureOn('sources', useFeatures())
  return (
    <nav className="segmented library-segment" aria-label="Library sections">
      {PARTS.filter((p) => p.id !== 'updates' || sourcesOn).map((p) => (
        <a key={p.id} href={routeHref(p.route)} className={p.id === current ? 'on' : undefined} aria-current={p.id === current ? 'page' : undefined}>{p.label}</a>
      ))}
    </nav>
  )
}
