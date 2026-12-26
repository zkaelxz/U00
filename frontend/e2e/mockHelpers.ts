import { expect, type Page, type Route } from '@playwright/test'

import { ME } from './authMocks'
import { answeredSameTitle } from './sameTitle'
import { isUsagePing } from './usagePing'

// Resolves once no finite CSS transition or animation is still running (an endless spinner or a scroll-driven effect never ends), so a
// layout read after a hover or focus sees the end state rather than a frame in between.
export const animationsSettled = (page: Page) =>
  expect
    .poll(() =>
      page.evaluate(() =>
        document.getAnimations().filter((a) => a.timeline instanceof DocumentTimeline && a.playState === 'running' && a.effect?.getComputedTiming().endTime !== Infinity).length))
    .toBe(0)

// Runs the page's fake clock forward (page.clock.install() first, before goto) so a timer that should NOT
// have fired is proven absent without sitting out its interval. The evaluate round trip lets requests the
// timers started reach the route handlers before the caller counts them.
export async function runClock(page: Page, ms: number) {
  await page.clock.runFor(ms)
  await page.evaluate(() => undefined)
}

export const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, json: body })

// Catch-all for writes: GETs reach the seeded API, any other /api call nothing else handles is aborted and
// recorded (a spec asserts the list stays empty so the shared library is never written). Register it first:
// Playwright tries the most recent route first, so this one only catches what the spec's own routes leave alone.
export async function guardWrites(page: Page): Promise<string[]> {
  const unmocked: string[] = []
  await page.route('**/api/**', (route) => {
    if (isUsagePing(route.request())) return route.fulfill({ status: 204 })
    const r = route.request()
    if (r.method() === 'GET') return route.fallback()
    if (answeredSameTitle(route)) return
    unmocked.push(`${r.method()} ${r.url()}`)
    return route.abort()
  })
  return unmocked
}

// The base every mocked spec starts from: the write guard, and the session is auth-off.
export async function mockAppShell(page: Page): Promise<string[]> {
  const unmocked = await guardWrites(page)
  await page.route(/\/api\/auth\/me$/, (route) => json(route, ME.authOff))
  return unmocked
}

export async function expectNoSidewaysScroll(page: Page) {
  const { scroll, client } = await page.evaluate(() => ({
    scroll: document.documentElement.scrollWidth,
    client: document.documentElement.clientWidth,
  }))
  expect(scroll, 'page scrolls sideways').toBeLessThanOrEqual(client)
}

// The Library's Filters or View, a menu each on a computer and a sheet each on a phone: opens it unless it is already
// open, and returns its panel.
async function openLibraryPanel(page: Page, name: 'Filters' | 'View') {
  const panel = page.getByRole('group', { name, exact: true }).or(page.getByRole('dialog', { name, exact: true }))
  if (!(await panel.isVisible())) await page.locator('.library-toolbar').locator('summary, button').filter({ hasText: new RegExp(`^${name}`) }).click()
  return panel
}
export const openLibraryFilters = (page: Page) => openLibraryPanel(page, 'Filters')
export const openLibraryView = (page: Page) => openLibraryPanel(page, 'View')

/** Picks from the Library's View and closes it again. */
export async function setLibraryView(page: Page, pick: {
  layout?: 'Cards' | 'Covers' | 'List'
  sort?: string
  group?: 'None' | 'Series' | 'Media type' | 'Status'
}) {
  const view = await openLibraryView(page)
  if (pick.layout) await view.getByRole('radio', { name: pick.layout, exact: true }).check()
  if (pick.sort) await view.getByLabel('Sort by').selectOption(pick.sort)
  if (pick.group) await view.getByRole('radio', { name: pick.group, exact: true }).check()
  await page.keyboard.press('Escape')
  await expect(view).toBeHidden()
}

/** Opens every closed fold on the page by clicking it, so a test can read rows inside Models' groups. */
export async function openAllFolds(page: Page, o: { engines?: boolean } = {}) {
  // The engines render once the overview loads; folds clicked before that would be missed.
  await page.locator(o.engines === false ? '.model-groups details.section' : '.model-groups .model-engines > li').first().waitFor({ state: 'attached' })
  await page.evaluate(() => {
    document.querySelectorAll<HTMLElement>('.model-groups details.section:not([open]) > summary').forEach((s) => s.click())
  })
}
