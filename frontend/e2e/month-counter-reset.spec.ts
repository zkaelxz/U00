import { expect, test } from './fixtures'
import { openSettingsGroups } from './settingsNav'

// Settings > Spending: reset the month counter (confirm), see both figures, undo.
test('spending: reset this month\'s counter with a confirm, then undo', async ({ page }) => {
  const settingsRoute = '**/api/settings'
  let resetAt: string | null = null
  let unpriced = 0
  const status = () => ({
    month_unpriced_calls: unpriced,
    month_spend_usd: 12.5,
    month_spend_counted_usd: resetAt ? 0 : 12.5,
    month_spend_reset_at: resetAt,
  })
  await page.route(settingsRoute, async (route) => {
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
  await expect(box).toContainText('Keeps your history, starts counting from now.')
  await expect(page.getByTestId('month-spend')).toHaveText('This month: $12.50 · cap $20.00')
  await box.locator('summary').click()
  await box.getByRole('button', { name: /Reset this month's counter/ }).click()
  await box.getByRole('button', { name: /Confirm reset/ }).click()
  await expect(page.getByTestId('month-spend')).toContainText('counted toward the cap since reset: $0.00')
  await expect(page.getByTestId('month-reset-at')).toBeVisible()
  await box.getByRole('button', { name: 'Undo reset' }).click()
  await expect(page.getByTestId('month-spend')).toHaveText('This month: $12.50 · cap $20.00')
  await expect(page.getByTestId('month-reset-at')).toHaveCount(0)
  // Calls the cap can't count are named beside the amount.
  unpriced = 3
  await page.reload()
  await expect(page.getByTestId('month-spend')).toHaveText('This month: $12.50, plus 3 calls with no known price · cap $20.00')
})
