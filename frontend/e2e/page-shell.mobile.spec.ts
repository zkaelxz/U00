import { expect, test, type Page } from '@playwright/test'

import { expectUniformShell } from './pageShellHelpers'
import { openSettingsGroups } from './settingsNav'

// The colour the browser's own bars take, checked against the page behind them.
async function expectBarsMatchPage(page: Page): Promise<string> {
  const read = () => page.evaluate(() => ({
    bar: document.querySelector('meta[name="theme-color"]')!.getAttribute('content'),
    page: getComputedStyle(document.documentElement).getPropertyValue('--bg').trim(),
  }))
  await expect.poll(async () => { const c = await read(); return c.bar === c.page }).toBe(true)
  return (await read()).page
}

for (const theme of ['light', 'dark'] as const) {
  test(`phone: every page shares one column, header gap and left edge, no sideways scroll (${theme})`, async ({ page }) => {
    test.setTimeout(120_000)
    await expectUniformShell(page, theme)
    if (theme === 'light') return

    const seen = [await expectBarsMatchPage(page)]
    await page.getByRole('button', { name: 'More', exact: true }).tap()
    for (const name of ['Sepia', 'Match this device']) {
      await page.getByRole('button', { name: /^Theme: / }).tap()
      await page.getByRole('menuitemradio', { name, exact: true }).tap()
      await expect(page.getByRole('button', { name: `Theme: ${name}` })).toBeVisible()
      seen.push(await expectBarsMatchPage(page))
    }
    await page.emulateMedia({ colorScheme: 'dark' })
    expect(await expectBarsMatchPage(page)).toBe(seen[0])
    await page.goto('/#/settings')
    await openSettingsGroups(page, 'My account and look')
    await page.locator('[aria-label="Display"]').getByLabel('Style', { exact: true }).selectOption('soft')
    seen.push(await expectBarsMatchPage(page))
    expect(new Set(seen).size).toBe(4)

    // Before the app itself has run: boot.js alone, from the saved choices.
    await page.route('**/assets/*.js', (route) => route.abort())
    await page.reload()
    await expect(page.locator('#boot-static')).toBeAttached()
    expect(await expectBarsMatchPage(page)).toBe(seen[3])
  })
}
