// Pure helpers for the Feature use pane: names for people, and why a page may not have been reachable.
import { featureOn, type Features } from '../../api/features'
import { NAV_ITEMS } from '../../nav/navItems'
import type { Route } from '../../router'
import type { UsageOverview, UsageRow } from '../../types/diagnostics'

export interface HiddenContext {
  developerMode: boolean
  simple: boolean
  features: Features | undefined
}

const navItemFor = (name: string) =>
  NAV_ITEMS.find((i) => i.target.name === name || i.rail?.active.includes(name as Route['name']))

/** Why the person could not have opened this page, or null when nothing hides it. A page no menu item covers is never hidden. */
export function hiddenReason(name: string, ctx: HiddenContext): string | null {
  const item = navItemFor(name.split(':')[0])
  if (!item) return null
  if (item.developerMode && !ctx.developerMode) return 'needs Developer Mode'
  if (item.feature && !featureOn(item.feature, ctx.features)) return 'switched off'
  if (item.advanced && ctx.simple) return 'Simple view hides it'
  return null
}

export function pageLabel(name: string): string {
  return name.replace(/^drama:/, 'title: ').replace(/-/g, ' ')
}

export interface NeverOpened {
  name: string
  reason: string | null
}

/** Every page the server knows that has no stored open. `known_pages` is the server's full list, not the menu's. */
export function neverOpened(data: UsageOverview, ctx: HiddenContext): NeverOpened[] {
  const opened = new Set(data.pages.filter((r) => r.total > 0).map((r) => r.name))
  return data.known_pages
    .filter((name) => !opened.has(name))
    .map((name) => ({ name, reason: hiddenReason(name, ctx) }))
}

export const rowText = (r: UsageRow): string => `${r.last30} in 30 days · ${r.total} in total`
