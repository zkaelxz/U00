import { expect, test } from '@playwright/test'

import { guardWrites, mockDiagnostics } from './diagnosticsConsolidateMocks'
import { diagTab } from './diagnosticsTabsNav'
import { installHitArea } from './hitArea'
import { expectNoSidewaysScroll } from './mockHelpers'

// Phone project (390x844, touch): Diagnostics lists its panes, and a tap opens one on its own page under a Back row.

test.beforeEach(async ({ page }) => {
  await installHitArea(page)
})

for (const width of [360, 390]) {
  test(`phone ${width}: the panes are 44px rows under three headings, and one opens on its own page`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 })
    const unmocked = await guardWrites(page)
    await mockDiagnostics(page)
    await page.goto('/#/diagnostics')
    const list = page.getByRole('tablist', { name: 'Diagnostics' })
    await expect(list.getByRole('tab')).toHaveText(['Setup›', 'Packages and installs›', 'Cloud models›', 'On disk›', 'In memory›',
      'Test models›', 'Speaker detection›', 'Resources and ports›', 'Feature use›', 'Log›', 'Reset library›'])
    await expect(list.locator('.ui-tab-group')).toHaveText(['Install', 'Models', 'This PC'])
    for (const row of await list.getByRole('tab').all()) {
      expect(await row.evaluate((e) => window.hitHeight(e)), await row.innerText()).toBeGreaterThanOrEqual(44)
    }
    await expect(diagTab(page, 'Reset library')).toHaveClass(/ui-phone-row-danger/)
    // The list is the whole page until a row is tapped.
    await expect(page.locator('.diag-panel:not([hidden])')).toBeHidden()
    await expectNoSidewaysScroll(page)

    await diagTab(page, 'Resources and ports').tap()
    await expect(page.locator('.ui-phone-back-current')).toHaveText('Resources and ports')
    await expect(page.locator('.diag-panel:not([hidden]) .section').first()).toBeVisible()
    await page.getByRole('button', { name: 'Diagnostics' }).tap()
    await expect(diagTab(page, 'Resources and ports')).toBeFocused()
    // The phone's own Back returns to the list too.
    await diagTab(page, 'Log').tap()
    await expect(page.locator('.ui-phone-back-current')).toHaveText('Log')
    await page.goBack()
    await expect(list).toBeVisible()
    await expect(page).toHaveURL(/#\/diagnostics$/)
    expect(unmocked).toEqual([])
  })
}

test('a link to a pane opens it, with no sideways scroll', async ({ page }) => {
  await guardWrites(page)
  await mockDiagnostics(page)
  for (const tab of ['packages', 'model-status', 'models', 'loaded', 'system', 'log']) {
    await page.goto(`/#/diagnostics?tab=${tab}`)
    await expect(page.locator('.diag-panel:not([hidden]) .section').first()).toBeVisible()
    await expectNoSidewaysScroll(page)
  }
})

test('a link to a card opens its pane at the card, and Back goes to the list', async ({ page }) => {
  await guardWrites(page)
  await mockDiagnostics(page)
  await page.goto('/#/diagnostics?card=reset')
  await expect(page.locator('.ui-phone-back-current')).toHaveText('Reset library')
  await expect(page.locator('.diag-panel:not([hidden]) .section-title', { hasText: /^Reset library/ })).toBeInViewport()
  await expectNoSidewaysScroll(page)
  await page.getByRole('button', { name: 'Diagnostics' }).tap()
  await expect(diagTab(page, 'Reset library')).toBeFocused()
  await page.evaluate(() => { window.location.hash = '#/diagnostics?card=ports' })
  await expect(page.locator('.ui-phone-back-current')).toHaveText('Resources and ports')
  await expect(page.locator('.diag-panel:not([hidden]) .section-title', { hasText: /^Ports/ })).toBeInViewport()
})

test('the badge says what it counts, on its row and on the Back row', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 })
  await guardWrites(page)
  await mockDiagnostics(page, { ffmpegFound: false })
  await page.goto('/#/diagnostics')
  await expect(diagTab(page, 'Setup')).toHaveText('Setup1 to look at›')
  await expect(diagTab(page, 'Log')).not.toContainText('to look at')
  await expectNoSidewaysScroll(page)
  await diagTab(page, 'Setup').tap()
  await expect(page.locator('.ui-phone-back .pill')).toHaveText('1 to look at')
  await expectNoSidewaysScroll(page)
})
