import { parseRoute, routeHref, type Route } from '../router'
import { pageHeading } from './documentTitle'

const KEY = 'baiheNavIdx'

let current = -1

/**
 * Numbers the browser's history entries as this app visits them (0 is the first page of the tab), so
 * "is there an earlier page of ours to go back to" does not depend on the Navigation API (Safari and
 * Firefox lack it). A new entry has no number yet; a back or forward lands on one that already has it.
 * Idempotent: hashchange and popstate both call it for the same navigation.
 */
export function stampNavEntry(): number {
  const state = (window.history.state ?? {}) as Record<string, unknown>
  const seen = state[KEY]
  if (typeof seen === 'number') {
    current = seen
    return current
  }
  current += 1
  window.history.replaceState({ ...state, [KEY]: current }, '')
  return current
}

const FROM_KEY = 'baiheTitleFrom'

/** A page to return to: its address and the name its tab showed. */
export interface PageRef {
  href: string
  name: string
}

// Pages that show one title: moving between them stays inside the title, so its Back keeps the page that opened it.
const titleOf = (r: Route): number | null =>
  r.name === 'drama' || r.name === 'watch' || r.name === 'read' || r.name === 'comic' || r.name === 'comic-edit' ? r.id : null

// Titles known to share a series, each mapped to the same set. A route carries only the title id, so the pages that read a
// series (its episodes) report it here; going from one episode to another then keeps the page the series was opened from
// (owner decision 2026-12-25), as moving between one title's own pages does.
const seriesOf = new Map<number, Set<number>>()

/** Records that these titles are episodes of one series. */
export function noteSeriesTitles(ids: readonly number[]): void {
  const group = new Set(ids)
  for (const id of ids) seriesOf.get(id)?.forEach((other) => group.add(other))
  group.forEach((id) => seriesOf.set(id, group))
}

const sameTitle = (a: number | null, b: number): boolean => a === b || (a !== null && !!seriesOf.get(a)?.has(b))

let titleFrom: PageRef | null = null

/**
 * The page outside the current title (or its series' episodes) that opened it (Library, a series, Jobs, search...), or null when the
 * title was opened directly. Kept in each history entry's state, so a browser back or forward onto a title
 * restores the page that entry was opened from rather than wherever the person was last.
 */
export function titleOrigin(): PageRef | null {
  return titleFrom
}

export function noteTitleOrigin(oldUrl: string, heading: string): void {
  const state = (window.history.state ?? {}) as Record<string, unknown>
  if (FROM_KEY in state) {
    titleFrom = (state[FROM_KEY] as PageRef | null) ?? null
    return
  }
  const to = titleOf(parseRoute(window.location.hash))
  const fromRoute = parseRoute(new URL(oldUrl, window.location.href).hash)
  if (to === null) titleFrom = null
  else if (!sameTitle(titleOf(fromRoute), to)) titleFrom = { href: routeHref(fromRoute), name: heading }
  window.history.replaceState({ ...state, [FROM_KEY]: titleFrom }, '')
}

/** Installed before the first render, so the note is written before the title page reads it. */
export function trackTitleOrigins(): void {
  const state = (window.history.state ?? {}) as Record<string, unknown>
  titleFrom = (state[FROM_KEY] as PageRef | null | undefined) ?? null
  // The tab still shows the page being left: the new page sets its own title only once it renders.
  window.addEventListener('hashchange', (e) => noteTitleOrigin(e.oldURL, pageHeading(document.title)))
}
