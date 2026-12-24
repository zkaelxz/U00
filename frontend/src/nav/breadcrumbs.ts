import type { Route } from '../router'
import { routeHref } from '../router'
import { NAV_ITEMS, PAGE_NAMES } from './navItems'

export interface Crumb {
  label: string
  /** Absent on the last crumb, which is the current page. */
  href?: string
}

interface CrumbOptions {
  /** The title the page already loaded; a placeholder is used until it arrives. */
  title?: string | null
  /** The Watch page's last crumb: Listen for an audio title. */
  verb?: 'Watch' | 'Listen'
}

const labelOf = (name: Route['name']): string => NAV_ITEMS.find((i) => i.target.name === name)?.label ?? name

// Pages that draw a breadcrumb row, so the header's Back would be a second way up beside it.
const TRAIL_ROUTES: ReadonlySet<Route['name']> = new Set([
  'library-tools', 'read', 'watch', 'comic', 'comic-edit', 'source-read', 'series-list', 'series', 'manga-series', 'manga-read', 'move-series',
])

export const hasCrumbTrail = (route: Route): boolean => {
  // The top Series list is a Library tab, so it has the tabs and no trail; a streamer's folder under it has a trail.
  if (route.name === 'series-list') return route.streamer !== undefined
  return TRAIL_ROUTES.has(route.name) || (route.name === 'help' && !!route.s)
}

/**
 * The trail for a nested page; empty for a top-level menu destination and for
 * any route this does not know, so those pages render no breadcrumb. Labels
 * are returned whole: cutting long ones is the stylesheet's job, so the
 * accessible name and the tooltip keep the full text.
 */
export function routeCrumbs(route: Route, opts: CrumbOptions = {}): Crumb[] {
  const library: Crumb = { label: labelOf('library'), href: routeHref({ name: 'library' }) }
  switch (route.name) {
    case 'library-tools':
      return [library, { label: labelOf('library-tools') }]
    case 'read':
    case 'comic':
      return [
        library,
        { label: opts.title || `Title #${route.id}`, href: routeHref({ name: 'drama', id: route.id, stage: null }) },
        { label: route.name === 'read' ? 'Reader' : 'Comic' },
      ]
    case 'comic-edit':
      return [
        library,
        { label: opts.title || `Title #${route.id}`, href: routeHref({ name: 'drama', id: route.id, stage: null }) },
        { label: 'Comic', href: routeHref({ name: 'comic', id: route.id, page: route.page }) },
        { label: 'Editor' },
      ]
    case 'source-read':
      return [{ label: PAGE_NAMES.online, href: routeHref({ name: 'sources' }) }, { label: opts.title || 'Chapter' }]
    case 'move-series':
      return route.kind === 'saved'
        ? [
            { label: 'Saved manga', href: routeHref({ name: 'manga' }) },
            { label: opts.title || route.series_id, href: routeHref({ name: 'manga-series', source: route.source, series: route.series_id }) },
            { label: 'Continue from another site' },
          ]
        : [{ label: PAGE_NAMES.online, href: routeHref({ name: 'sources' }) }, { label: 'Move to another site' }]
    case 'follow':
    case 'watch':
      return [
        library,
        { label: opts.title || `Title #${route.id}`, href: routeHref({ name: 'drama', id: route.id, stage: null }) },
        { label: route.name === 'follow' ? 'Follow along' : opts.verb ?? 'Watch' },
      ]
    case 'settings':
      return route.section ? [{ label: labelOf('settings'), href: routeHref({ name: 'settings' }) }, { label: route.section === 'uploads' ? 'Uploads' : 'Developer mode' }] : []
    case 'benchmark':
      return [{ label: labelOf('diagnostics'), href: routeHref({ name: 'diagnostics' }) }, { label: labelOf('benchmark') }]
    default:
      return []
  }
}
