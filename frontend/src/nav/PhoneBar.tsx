/*
 * Bottom tab bar for screens 640px and narrower, outside title workspaces and readers (those keep the header's
 * Menu button, since their bottom edge belongs to their own actions), except the Simple check page, which asks for it
 * and keeps its own bar just above it (nav/phoneBarRequest.ts). The destinations the registry places on the bar and the
 * person's permissions allow, and More, which opens the drawer with everything else, Jobs included. Tapping the tab
 * you are under returns to its first page, or scrolls that page to the top.
 */
import { usePublishedHeight } from '../hooks/usePublishedHeight'
import { routeHref, type Route } from '../router'
import { NAV_DRAWER_ID } from './NavDrawer'
import { visibleRailGroups, type NavContext } from './navItems'
import { navIconPath } from './navIcons'
import { Icon } from './navLinks'
import './phoneBar.css'

const MORE_ICON = 'M5 12h.01M12 12h.01M19 12h.01'

// A link to the address already shown changes nothing, so that tap scrolls up; any other follows the link.
function scrollTopIfThere(e: React.MouseEvent, here: boolean) {
  if (!here || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return
  e.preventDefault()
  window.scrollTo({ top: 0 })
}

export function PhoneBar({ route, context, moreOpen, onMore, words = false }: { route: Route; context: NavContext; moreOpen: boolean; onMore: () => void; words?: boolean }) {
  // A page with its own bottom bar leaves this much room under it.
  const barRef = usePublishedHeight('--phone-bar-h')
  const items = visibleRailGroups(context)
    .flatMap((g) => g.items)
    .filter(({ item }) => item.bar !== null)
    .sort((a, b) => a.item.bar! - b.item.bar!)
  return (
    <nav ref={barRef} className={words ? 'phone-bar is-words' : 'phone-bar'} aria-label="Quick">
      {items.map(({ item, active }) => (
        <a
          key={item.label}
          href={routeHref(item.target)}
          aria-current={active.includes(route.name) ? 'page' : undefined}
          onClick={(e) => scrollTopIfThere(e, routeHref(route) === routeHref(item.target))}
        >
          <Icon d={navIconPath(item.label)} />
          <span>{item.label}</span>
        </a>
      ))}
      <button type="button" aria-expanded={moreOpen} aria-controls={NAV_DRAWER_ID} onClick={onMore}>
        <Icon d={MORE_ICON} />
        <span>More</span>
      </button>
    </nav>
  )
}
