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
  await expect(page.getByTestId('month-spend')).toHaveText(/^This month: \$12\.50 · cap \$20\.00 · resets 1 [A-Z][a-z]{2}$/)
  await expect(page.getByTestId('spend-meter')).toHaveAttribute('aria-label', /^\$12\.50 of the \$20\.00 cap used/)
  await box.locator('summary').click()
  await box.getByRole('button', { name: /Reset this month's counter/ }).click()
  await box.getByRole('button', { name: /Confirm reset/ }).click()
  await expect(page.getByTestId('month-spend')).toContainText('counted toward the cap since reset: $0.00')
  await expect(page.getByTestId('month-reset-at')).toBeVisible()
  await box.getByRole('button', { name: 'Undo reset' }).click()
  await expect(page.getByTestId('month-spend')).toHaveText(/^This month: \$12\.50 · cap \$20\.00 · resets 1 [A-Z][a-z]{2}$/)
  await expect(page.getByTestId('month-reset-at')).toHaveCount(0)
  // Calls the cap can't count are named beside the amount.
  unpriced = 3
  await page.reload()
  await expect(page.getByTestId('month-spend')).toHaveText(/^This month: \$12\.50, plus 3 calls with no known price · cap \$20\.00 · resets 1 [A-Z][a-z]{2}$/)
})

// The Spending card's bar and people lines. /api/admin/users is mocked; nothing is changed.
const person = (id: number, name: string, spend: number, limit: number | null) => ({
  id, email: `${name.toLowerCase()}@example.com`, display_name: name, is_admin: false, is_active: true,
  has_google_binding: true, created_at: '2026-09-29T10:00:00Z', permissions: ['library.read'], active_sessions: 0,
  is_self: false, month_paid_spend_usd: spend, monthly_paid_cap_usd: limit,
})

test('spending: each person\'s spend adds up with the owner\'s at the PC, and Change opens that person\'s row', async ({ page }) => {
  await page.route('**/api/settings', async (route) => {
    const body = await (await route.fetch()).json()
    await route.fulfill({ json: {
      ...body, effective_monthly_cap_usd: 60, month_spend_usd: 36.4, month_spend_counted_usd: 36.4, month_spend_reset_at: null,
      preferences: { ...body.preferences, spend_warning_usd: 50 },
    } })
  })
  await page.route('**/api/admin/users', (route) => route.fulfill({ json: {
    member_permissions: [], at_pc_month_paid_spend_usd: 26.1,
    users: [person(2, 'Sam', 3.1, 10), person(3, 'Kim', 7.2, 15)],
  } }))
  await page.goto('/#/settings')
  await openSettingsGroups(page, 'Costs')
  await expect(page.getByTestId('spend-meter')).toHaveAttribute('aria-label', '$36.40 of the $60.00 cap used; warning at $50.00')
  const people = page.getByTestId('spend-people')
  await expect(people).toContainText('By person: At the PC $26.10 · Sam $3.10 · Kim $7.20')
  await expect(people.locator('.spend-limit')).toHaveText([/^Sam's limit \$10\.00 Change$/, /^Kim's limit \$15\.00 Change$/])
  await people.locator('.spend-limit', { hasText: 'Kim' }).getByRole('link', { name: 'Change' }).click()
  await expect(page).toHaveURL(/#\/admin\?card=people&user=3$/)
  const kim = page.locator('details.admin-person', { hasText: 'kim@example.com' })
  await expect(kim).toHaveAttribute('open', '')
  await expect(kim.getByRole('textbox', { name: 'Paid limit a month (USD)' })).toBeInViewport()
  await expect(page.locator('details.admin-person', { hasText: 'sam@example.com' })).not.toHaveAttribute('open', '')
})
