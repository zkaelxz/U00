/*
 * One list of the app's navigation items. The left rail, the nav drawer, the
 * command palette and the Menu items all read it, so a new page is added
 * here once.
 *
 * `requires` records the permission the page's data routes need
 * (docs/remote-access-decision.md). It hides an item only where
 * `hideWithoutPermission` is set; the server stays the authority either way.
 */
import { featureOn, type FeatureName, type Features } from '../api/features'
import type { PcMode } from '../api/pcOnly'
import { holds } from '../pages/diagnostics/adminUsers'
import type { Route } from '../router'
import type { SessionState } from '../hooks/useSession'

/** Viewport width from which the side dock replaces the header menu and drawer. The phone CSS runs to 640px, so the dock starts where it stops. */
export const DOCK_MIN_WIDTH = 641

/** What each page is called wherever it is named: menu, bars, segments and links all read this. */
export const PAGE_NAMES = {
  library: 'Library',
  updates: 'Updates',
  series: 'Series',
  history: 'History',
  /** The whole area for series read on sites without adding them to the Library. */
  online: 'Online',
  browse: 'Browse',
  tracked: 'Tracked series',
  recent: 'Recently read',
  add: 'Add',
  text: 'Text',
} as const

type RailGroup = 'everyday' | 'tools' | 'system'

/** Rail groups in on-screen order; the everyday pages need no heading. */
const RAIL_GROUPS: { id: RailGroup; heading: string | null }[] = [
  { id: 'everyday', heading: null },
  { id: 'tools', heading: 'Tools' },
  { id: 'system', heading: 'System' },
]

/** Where an item sits in the left rail. `active` is separate from the item's own because the rail has a row per page where the header folds several into one. */
interface RailSlot {
  group: RailGroup
  active: Route['name'][]
}

interface NavItem {
  label: string
  target: Route
  /** Permission the page's reads need; null when any signed-in caller may open it. */
  requires: string | null
  /** Hide the item from callers without `requires`. Off where the page still shows something useful or the owner hasn't decided. */
  hideWithoutPermission: boolean
  /** A second permission that also shows a hidden-without-permission item, for a page with two uses. */
  orRequires: string | null
  /** Shown only on the main PC. */
  pcOnly: boolean
  /** Shown only while Developer Mode is on. */
  developerMode: boolean
  /** An admin or system page: listed only in the Advanced view. */
  advanced: boolean
  /** Hidden while this feature switch is off (lib/features.py). */
  feature: FeatureName | null
  /** A live count shown beside the label; the surface that renders the item supplies the number. */
  badge: 'running-jobs' | null
  /** Null when the left rail does not list the item. */
  rail: RailSlot | null
  /** Place on the phone's bottom bar, lowest first; null leaves it to the drawer. */
  bar: number | null
}

function item(
  label: string,
  target: Route,
  over: Partial<Pick<NavItem, 'requires' | 'hideWithoutPermission' | 'orRequires' | 'pcOnly' | 'developerMode' | 'advanced' | 'rail' | 'bar' | 'badge' | 'feature'>> = {},
): NavItem {
  return { label, target, requires: null, hideWithoutPermission: false, orRequires: null, pcOnly: false, developerMode: false, advanced: false, rail: null, bar: null, badge: null, feature: null, ...over }
}

// Order is the on-screen order within each rail group.
export const NAV_ITEMS: NavItem[] = [
  item(PAGE_NAMES.library, { name: 'library' }, {
    requires: 'library.read',
    bar: 1,
    rail: { group: 'everyday', active: ['library', 'history', 'drama', 'read', 'follow', 'watch', 'comic', 'comic-edit', 'series-list', 'series'] },
  }),
  // Series read on sites rather than kept in the Library: Browse (the site list, one search across every site and each
  // site's settings), the tracked series, what is new and what was read last, switched by the Online segment.
  item(PAGE_NAMES.online, { name: 'sources' }, {
    requires: 'library.read',
    feature: 'sources',
    bar: 2,
    rail: { group: 'everyday', active: ['sources', 'sources-manage', 'following', 'updates', 'online-history', 'source-read', 'move-series'] },
  }),
  // Adding a title from a link, a file or by hand, with Discover as its other tab. Which actions it offers follows the
  // person's rights (making a title, Import from a link), so a read-only account still sees the page.
  item(PAGE_NAMES.add, { name: 'make-subtitles' }, {
    requires: 'library.read',
    bar: 3,
    rail: { group: 'everyday', active: ['make-subtitles', 'discover'] },
  }),
  item(PAGE_NAMES.text, { name: 'translate' }, {
    requires: 'library.read',
    rail: { group: 'tools', active: ['translate'] },
  }),
  item('Live', { name: 'live' }, { requires: 'library.read', bar: 4, rail: { group: 'tools', active: ['live'] } }),
  // The header's Jobs button is the glance; this is the page.
  item('Jobs', { name: 'jobs' }, {
    requires: 'library.read',
    badge: 'running-jobs',
    rail: { group: 'system', active: ['jobs'] },
  }),
  item('Library tools', { name: 'library-tools' }, {
    requires: 'library.read',
    advanced: true,
    rail: { group: 'system', active: ['library-tools', 'manga', 'manga-series', 'manga-read'] },
  }),
  item('People and access', { name: 'admin' }, {
    requires: 'admin.users.read',
    advanced: true,
    hideWithoutPermission: true,
    rail: { group: 'system', active: ['admin'] },
  }),
  item('Diagnostics', { name: 'diagnostics' }, {
    requires: 'admin.diagnostics',
    advanced: true,
    hideWithoutPermission: true,
    rail: { group: 'system', active: ['diagnostics'] },
  }),
  item('Benchmark Lab', { name: 'benchmark' }, {
    requires: 'admin.diagnostics',
    advanced: true,
    hideWithoutPermission: true,
    developerMode: true,
    rail: { group: 'system', active: ['benchmark'] },
  }),
  // Last in System so the admin pages sit together above it. A member sees only My account and look here, which needs library.read.
  item('Settings', { name: 'settings' }, { requires: 'library.read', rail: { group: 'system', active: ['settings'] } }),
]

/** Pages that belong to no menu entry: the share picker is a hand-off and Help is opened from anywhere. */
export const UNLISTED_ROUTES: readonly Route['name'][] = ['share', 'help']

export interface NavContext {
  session: SessionState
  pcMode: PcMode
  developerMode: boolean
  /** The Simple view: admin and system pages are left out. Absent means everything is listed. */
  simple?: boolean
  /** Switched-off areas; absent means all on. */
  features?: Features
  /** Ids (`navId`) this person chose to hide; locked items are never hidden whatever is listed. */
  hidden?: readonly string[]
}

/** Stable id for hiding: the target route name, which no two items share. */
export const navId = (i: NavItem): string => i.target.name

/** Library and Settings stay so a person cannot hide the way back to their titles or to this choice. */
const LOCKED_NAV_IDS: readonly string[] = ['library', 'settings']
export const isNavLocked = (i: NavItem): boolean => LOCKED_NAV_IDS.includes(navId(i))

function isHiddenByChoice(i: NavItem, ctx: NavContext): boolean {
  return !isNavLocked(i) && (ctx.hidden ?? []).includes(navId(i))
}

function isAllowed(i: NavItem, ctx: NavContext): boolean {
  if (i.hideWithoutPermission && i.requires && !holds(ctx.session, i.requires)
      // Only a /me that lists it: an unknown session would show the item to every member.
      && !(i.orRequires && ctx.session.status === 'ready' && holds(ctx.session, i.orRequires))) return false
  // 'unknown' hides PC-only items: they wait for /api/meta rather than showing optimistically.
  if (i.pcOnly && ctx.pcMode !== 'local') return false
  if (i.developerMode && !ctx.developerMode) return false
  if (i.advanced && ctx.simple) return false
  if (i.feature && !featureOn(i.feature, ctx.features)) return false
  return true
}

function isVisible(i: NavItem, ctx: NavContext): boolean {
  return isAllowed(i, ctx) && !isHiddenByChoice(i, ctx)
}

/** Every item this person may see before their own hiding, once each in registry order: the "Menu items" list. */
export function customizableNavItems(ctx: NavContext): NavItem[] {
  return NAV_ITEMS.filter((i) => isAllowed(i, ctx))
}

/** Items the menu shows this person, hiding applied; the palette reads this too. */
export function visibleNavItemsFor(ctx: NavContext): NavItem[] {
  return customizableNavItems(ctx).filter((i) => !isHiddenByChoice(i, ctx))
}

interface RailItem {
  item: NavItem
  active: Route['name'][]
}

/** The left rail's groups for this person; a group with no visible item is dropped. */
export function visibleRailGroups(ctx: NavContext): { id: RailGroup; heading: string | null; items: RailItem[] }[] {
  return RAIL_GROUPS.map(({ id, heading }) => ({
    id,
    heading,
    items: NAV_ITEMS.filter((i) => i.rail?.group === id && isVisible(i, ctx)).map((i) => ({ item: i, active: i.rail!.active })),
  })).filter((g) => g.items.length > 0)
}
