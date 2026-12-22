/** The Library | Series | History switch: the pages are about titles you already have, so they share one place instead of each taking a sidebar entry. */
import { listAllSeries } from '../../api/series'
import { useLoad } from '../../hooks/useLoad'
import { PAGE_NAMES } from '../../nav/navItems'
import { routeHref, type Route } from '../../router'
import './library-segment.css'

type Part = 'library' | 'series' | 'history'

const PARTS: { id: Part; label: string; route: Route }[] = [
  { id: 'library', label: PAGE_NAMES.library, route: { name: 'library' } },
  { id: 'series', label: PAGE_NAMES.series, route: { name: 'series-list' } },
  { id: 'history', label: PAGE_NAMES.history, route: { name: 'history' } },
]

export function LibrarySegment({ current }: { current: Part }) {
  const series = useLoad(listAllSeries, 0)
  // No empty tab: it appears once there is a series, and stays on the Series page itself.
  const hasSeries = current === 'series' || !!series.data?.items.length
  return (
    <nav className="segmented library-segment" aria-label="Library sections">
      {PARTS.filter((p) => p.id !== 'series' || hasSeries).map((p) => (
        <a key={p.id} href={routeHref(p.route)} className={p.id === current ? 'on' : undefined} aria-current={p.id === current ? 'page' : undefined}>{p.label}</a>
      ))}
    </nav>
  )
}
