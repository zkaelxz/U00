import { expect, test } from '@playwright/test'

import { ME } from './authMocks'
import { json } from './mockHelpers'

// Add is one rail entry with two tabs (Add and Discover, the latter in Developer Mode). Browse is a rail entry of its own, and
// Updates and History are Library tabs, so each address lights one entry only.
test('the Add tabs move between Add and Discover, and Updates and History are Library tabs', async ({ page }) => {
  // Discover's tab and the links to it show only with Developer Mode on.
  await page.route(/\/api\/auth\/me$/, (route) => json(route, ME.authOff))
  await page.route(/\/api\/meta$/, (route) => json(route, { app: 'Baihe Studio', api_version: '0.1', environment: 'test', local: true }))
  await page.route('**/api/developer-mode', (route) => json(route, { developer_mode: true, quick_read_keep_pages: false }))
  await page.goto('/#/discover')
  const rail = page.getByRole('navigation', { name: 'Main' })
  const tabs = page.getByRole('navigation', { name: 'Add', exact: true })
  await expect(page.getByRole('heading', { level: 1, name: 'Add', exact: true })).toBeVisible()
  await expect(rail.getByRole('link', { name: 'Add', exact: true })).toHaveAttribute('aria-current', 'page')
  await expect(tabs.getByRole('link')).toHaveText(['Add', 'Discover'])
  await expect(tabs.getByRole('link', { name: 'Discover' })).toHaveAttribute('aria-current', 'page')

  await tabs.getByRole('link', { name: 'Add', exact: true }).click()
  await expect(page).toHaveURL(/#\/make-subtitles$/)
  await expect(tabs.getByRole('link', { name: 'Add', exact: true })).toHaveAttribute('aria-current', 'page')
  await expect(rail.getByRole('link', { name: 'Add', exact: true })).toHaveAttribute('aria-current', 'page')

  await rail.getByRole('link', { name: 'Online', exact: true }).click()
  await expect(page).toHaveURL(/#\/sources$/)
  await expect(page.getByRole('heading', { level: 1, name: 'Browse' })).toBeVisible()
  await expect(rail.locator('[aria-current="page"]')).toHaveCount(1)

  // Updates is a tab of Online and History one of Library, not rail entries: their area's entry stays lit.
  await expect(rail.getByRole('link', { name: 'Updates', exact: true })).toHaveCount(0)
  await expect(rail.getByRole('link', { name: 'History', exact: true })).toHaveCount(0)
  for (const [from, sections, tab, hash, area] of [
    ['#/sources', 'Online sections', 'Updates', '#/updates', 'Online'],
    ['#/library', 'Library sections', 'History', '#/history', 'Library'],
  ] as const) {
    await page.goto(`/${from}`)
    await page.getByRole('navigation', { name: sections }).getByRole('link', { name: tab, exact: true }).click()
    await expect(page).toHaveURL(new RegExp(`${hash}$`))
    await expect(page.getByRole('heading', { level: 1, name: tab })).toBeVisible()
    await expect(rail.getByRole('link', { name: area, exact: true })).toHaveAttribute('aria-current', 'page')
    await expect(rail.locator('[aria-current="page"]')).toHaveCount(1)
  }

  // Browse still points to Discover, for a title with no link yet.
  await rail.getByRole('link', { name: 'Online', exact: true }).click()
  // The floating menu closes a moment after the pointer leaves it. A click before that lands on the menu and keeps it open.
  await page.mouse.move(0, 0)
  await expect(page.locator('.app-rail')).not.toHaveClass(/is-open/)
  await page.getByRole('main').getByRole('link', { name: 'Discover', exact: true }).last().click()
  await expect(page).toHaveURL(/#\/discover$/)
})
