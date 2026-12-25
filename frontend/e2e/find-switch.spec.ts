import { expect, test } from '@playwright/test'

import { ME } from './authMocks'
import { json } from './mockHelpers'

// Add and Browse are rail entries of their own, and Updates and History are Library tabs, so each address lights one entry only.
test('Add has no tabs, an old Discover link lands on it, and Updates and History are Library tabs', async ({ page }) => {
  await page.route(/\/api\/auth\/me$/, (route) => json(route, ME.authOff))
  await page.route(/\/api\/meta$/, (route) => json(route, { app: 'Baihe Studio', api_version: '0.1', environment: 'test', local: true }))
  // Developer Mode on, where the Discover tab used to show: there is no tab strip either way.
  await page.route('**/api/developer-mode', (route) => json(route, { developer_mode: true, quick_read_keep_pages: false }))
  await page.goto('/#/discover')
  const rail = page.getByRole('navigation', { name: 'Main' })
  await expect(page.getByRole('heading', { level: 1, name: 'Add', exact: true })).toBeVisible()
  await expect(rail.getByRole('link', { name: 'Add', exact: true })).toHaveAttribute('aria-current', 'page')
  await expect(page.getByRole('navigation', { name: 'Add', exact: true })).toHaveCount(0)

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
})
