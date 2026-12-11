import type { Route } from '@playwright/test'

/** The New title field asks "is there a same title?" as a POST after a debounce, so whether it fires before a spec ends is timing:
 * every catch-all answers it with no matches instead of recording it as unmocked. A spec that mocks it itself registers later and wins. */
export function answeredSameTitle(route: Route): boolean {
  const r = route.request()
  if (r.method() !== 'POST' || new URL(r.url()).pathname !== '/api/dramas/same') return false
  void route.fulfill({ json: { items: [] } })
  return true
}
