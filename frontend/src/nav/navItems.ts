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

type RailGroup = 'library' | 'find' | 'tools' | 'system'

/** Rail groups in on-screen order; the first has no heading because the Library item itself heads it. */
const RAIL_GROUPS: { id: RailGroup; heading: string | null }[] = [
  { id: 'library', heading: null },
  { id: 'find', heading: 'Find and add' },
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
}

function item(
  label: string,
  target: Route,
  over: Partial<Pick<NavItem, 'requires' | 'hideWithoutPermission' | 'orRequires' | 'pcOnly' | 'developerMode' | 'advanced' | 'rail' | 'badge' | 'feature'>> = {},
): NavItem {
  return { label, target, requires: null, hideWithoutPermission: false, orRequires: null, pcOnly: false, developerMode: false, advanced: false, rail: null, badge: null, feature: null, ...over }
}

// Order is the on-screen order within each rail group.
export const NAV_ITEMS: NavItem[] = [
  item('Library', { name: 'library' }, {
    requires: 'library.read',
    rail: { group: 'library', active: ['library', 'drama', 'read', 'watch', 'comic', 'series-list', 'series'] },
  }),
  // Updates and History follow Library: both are about titles you already have. Updates waits for the Sources switch
  // like Browse, because its list is the new chapters of followed series.
  item('Updates', { name: 'updates' }, {
    requires: 'library.read',
    feature: 'sources',
    rail: { group: 'library', active: ['updates'] },
  }),
  // English series read online and only followed: a Library of their own, apart from the titles you translate.
  item('Following', { name: 'following' }, {
    requires: 'library.read',
    feature: 'sources',
    rail: { group: 'library', active: ['following'] },
  }),
  item('History', { name: 'history' }, {
    requires: 'library.read',
    rail: { group: 'library', active: ['history'] },
  }),
  item('Library tools', { name: 'library-tools' }, {
    requires: 'library.read',
    advanced: true,
    rail: { group: 'library', active: ['library-tools', 'manga', 'manga-series', 'manga-read'] },
  }),
  // The site list, one search across every site and each site's settings (Sources and Sites tabs).
  item('Browse', { name: 'sources' }, {
    requires: 'library.read',
    feature: 'sources',
    rail: { group: 'find', active: ['sources', 'sources-manage'] },
  }),
  // Adding a title from a link, a file or by hand, with Discover as its other tab. Which actions it offers follows the
  // person's rights (making a title, Import from a link), so a read-only account still sees the page.
  item('Find & Add', { name: 'make-subtitles' }, {
    requires: 'library.read',
    rail: { group: 'find', active: ['make-subtitles', 'discover'] },
  }),
  item('Text', { name: 'translate' }, {
    requires: 'library.read',
    rail: { group: 'tools', active: ['translate'] },
  }),
  item('Live', { name: 'live' }, { requires: 'library.read', rail: { group: 'tools', active: ['live'] } }),
  // The header's Jobs button is the glance; this is the page.
  item('Jobs', { name: 'jobs' }, {
    requires: 'library.read',
    badge: 'running-jobs',
    rail: { group: 'system', active: ['jobs'] },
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
  // The Assistant's routes are local_only(); the page also waits for Developer Mode.
  item('Assistant', { name: 'assistant' }, { pcOnly: true, developerMode: true, advanced: true, rail: { group: 'system', active: ['assistant'] } }),
  // Last in System so the admin pages sit together above it. A member sees only My account and look here, which needs library.read.
  item('Settings', { name: 'settings' }, { requires: 'library.read', rail: { group: 'system', active: ['settings', 'sharing'] } }),
]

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
