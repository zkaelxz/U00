// Counts which page is open for the private feature-use counter (see api/usage.ts). Keyed on the route's
// fixed name, never the hash, so a reader turning pages does not count; a title's stage counts as its own.
import { useEffect } from 'react'

import { recordPageOpen } from '../api/usage'
import { isStageId } from '../pages/workspace/stages'
import type { Route } from '../router'

// A page counts once it has stayed open this long, so a redirect straight through it (the reader sending
// a comic title to the comic reader) is one open, not two.
export const DWELL_MS = 1500

let lastCounted: string | null = null

export function usageKey(route: Route): string {
  return route.name === 'drama' && route.stage && isStageId(route.stage) ? `drama:${route.stage}` : route.name
}

/** Test hook: forget what was counted last. */
export function resetPageUse(): void {
  lastCounted = null
}

/** Counts `key` once it has stayed open DWELL_MS; returns the cancel. The remembered key outlives a re-render and
 *  StrictMode's second mount (cancel, then schedule again), so one open counts once. */
export function schedulePageCount(key: string): () => void {
  if (key === lastCounted) return () => undefined
  const timer = setTimeout(() => {
    lastCounted = key
    recordPageOpen(key)
  }, DWELL_MS)
  return () => clearTimeout(timer)
}

export function useCountPageOpen(route: Route, active: boolean): void {
  const key = usageKey(route)
  useEffect(() => (active ? schedulePageCount(key) : undefined), [key, active])
}
