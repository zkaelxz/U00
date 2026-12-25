import { expect, test } from './fixtures'
import type { Page } from '@playwright/test'
import { openSettingsGroups } from './settingsNav'
import { hitHeight, installHitArea } from './hitArea'

test.beforeEach(async ({ page }) => {
  await installHitArea(page)
})

// Phone project: the month-counter reset (confirm step, undo) fits 390px and keeps 44px targets.
async function noSideways(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
}

test('spending: reset with a confirm, then undo, on a phone', async ({ page }) => {
  let resetAt: string | null = null
  const status = () => ({
    month_spend_usd: 12.5,
    month_spend_counted_usd: resetAt ? 0 : 12.5,
    month_spend_reset_at: resetAt,
  })
  await page.route('**/api/settings', async (route) => {
    const res = await route.fetch()
    const body = await res.json()
    await route.fulfill({ json: { ...body, effective_monthly_cap_usd: 20, ...status() } })
  })
  await page.route('**/api/settings/month-counter/reset', (route) => {
    const before = status()
    resetAt = '2026-10-05T10:00:00.123456'
    return route.fulfill({ json: { before, after: status() } })
  })
  await page.route('**/api/settings/month-counter/undo', (route) => {
    const before = status()
    resetAt = null
    return route.fulfill({ json: { before, after: status() } })
  })
  await page.goto('/#/settings')
  await openSettingsGroups(page, 'Costs')
  const box = page.getByTestId('month-counter')
  await expect(page.getByTestId('month-spend')).toHaveText(/^This month: \$12\.50 · cap \$20\.00 · resets 1 [A-Z][a-z]{2}$/)
  await noSideways(page)

  await box.locator('summary').tap()
  const reset = box.getByRole('button', { name: /Reset this month's counter/ })
  expect(await hitHeight(reset)).toBeGreaterThanOrEqual(44)
  await reset.tap()
  const confirm = box.getByRole('button', { name: /Confirm reset/ })
  await expect(confirm).toBeVisible()
  expect(await hitHeight(confirm)).toBeGreaterThanOrEqual(44)
  await noSideways(page)
  await confirm.tap()

  await expect(page.getByTestId('month-spend')).toContainText('counted toward the cap since reset: $0.00')
  await expect(page.getByTestId('month-reset-at')).toBeVisible()
  const undo = box.getByRole('button', { name: 'Undo reset' })
  expect(await hitHeight(undo)).toBeGreaterThanOrEqual(44)
  await noSideways(page)
  await undo.tap()
  await expect(page.getByTestId('month-spend')).toHaveText(/^This month: \$12\.50 · cap \$20\.00 · resets 1 [A-Z][a-z]{2}$/)
  await expect(page.getByTestId('month-reset-at')).toHaveCount(0)
  await noSideways(page)
})

test('spending: the warning and cap marks stay apart and on the card on a phone', async ({ page }) => {
  let warn = 50
  await page.route('**/api/settings', async (route) => {
    const body = await (await route.fetch()).json()
    await route.fulfill({ json: {
      ...body, effective_monthly_cap_usd: 60, month_spend_usd: 36.4, month_spend_counted_usd: 36.4, month_spend_reset_at: null,
      preferences: { ...body.preferences, spend_warning_usd: warn },
    } })
  })
  // 50 of 60 is the design's own example (83%); 59 sits at the cap's end and 1 at the start.
  for (const amount of [50, 59, 1]) {
    warn = amount
    await page.goto('/#/settings')
    await openSettingsGroups(page, 'Costs')
    const meter = await page.getByTestId('spend-meter').boundingBox()
    const mark = await page.getByTestId('spend-meter-warn').boundingBox()
    const cap = await page.getByTestId('spend-meter-cap').boundingBox()
    if (!meter || !mark || !cap) throw new Error('spend meter not drawn')
    expect(mark.x).toBeGreaterThanOrEqual(meter.x)
    expect(mark.x + mark.width).toBeLessThanOrEqual(cap.x)
    expect(cap.x + cap.width).toBeLessThanOrEqual(meter.x + meter.width + 0.5)
    await noSideways(page)
  }
})
