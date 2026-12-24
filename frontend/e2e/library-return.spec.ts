import { expect, test } from '@playwright/test'

import { json, mockAppShell } from './mockHelpers'

// Leaving the Library for a title and coming Back lands on the same titles at the same place.

const TITLES = Array.from({ length: 60 }, (_, i) => ({
  id: i + 1, title_en: `Sample title ${i + 1}`, title_zh: null, media_type: 'novel', content_mode: null, status: 'translated',
  source_language: 'zh', custom_tags: [], release_date: null, is_private: false, owned_by_me: true, series_id: null, updated_at: null,
}))

test('Back from a title restores the filters and the scroll position', async ({ page }) => {
  await mockAppShell(page)
  await page.route((u) => u.pathname === '/api/library/dramas', (route) => json(route, { count: TITLES.length, items: TITLES }))
  await page.goto('/#/')
  await page.getByRole('button', { name: 'Favorite', exact: true }).click()
  await expect(page.getByTestId('filters-on')).toContainText('1 filter on')

  // The rows above the titles load on their own; the place is measured once they stand.
  await expect(page.getByRole('heading', { name: 'Continue' })).toBeVisible()
  const title = page.getByRole('link', { name: 'Sample title 40', exact: true }).first()
  await title.scrollIntoViewIfNeeded()
  const y = await page.evaluate(() => window.scrollY)
  expect(y).toBeGreaterThan(0)

  await page.evaluate(() => { window.location.hash = '#/settings' })
  await expect(page.getByRole('heading', { level: 1, name: 'Settings' })).toBeVisible()
  await page.evaluate(() => window.scrollTo(0, 0))
  await page.goBack()

  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(y)
  await expect(page.getByRole('button', { name: 'Favorite', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await page.getByRole('button', { name: 'Clear the filters that are on' }).click()
  await expect(page.getByTestId('filters-on')).toHaveCount(0)
})
