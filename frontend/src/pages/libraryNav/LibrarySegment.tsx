/** The phone's Library | Following | Updates | History switch: the three pages are about titles you already have, and the bottom bar has no room for all of them. */
import { featureOn } from '../../api/features'
import { useFeatures } from '../../hooks/useFeatures'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { routeHref, type Route } from '../../router'
import './library-segment.css'

type Part = 'library' | 'following' | 'updates' | 'history'

const PARTS: { id: Part; label: string; route: Route }[] = [
  { id: 'library', label: 'Library', route: { name: 'library' } },
  { id: 'following', label: 'Following', route: { name: 'following' } },
  { id: 'updates', label: 'Updates', route: { name: 'updates' } },
  { id: 'history', label: 'History', route: { name: 'history' } },
]

export function LibrarySegment({ current }: { current: Part }) {
  const phone = useMediaQuery('(max-width: 640px)')
  const sourcesOn = featureOn('sources', useFeatures())
  if (!phone) return null
  return (
    <nav className="segmented library-segment" aria-label="Library sections">
      {PARTS.filter((p) => (p.id !== 'updates' && p.id !== 'following') || sourcesOn).map((p) => (
        <a key={p.id} href={routeHref(p.route)} className={p.id === current ? 'on' : undefined} aria-current={p.id === current ? 'page' : undefined}>{p.label}</a>
      ))}
    </nav>
  )
}
