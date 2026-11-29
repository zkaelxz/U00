import { expect, test } from '@playwright/test'

// The groups under Organize each fold, start closed like the rest of the tab, and remember their state on this device.
test('Library tools: Export and the groups below it fold and remember it', async ({ page }) => {
  await page.goto('/#/library-tools')
  const fold = (name: string) => page.locator('details.section', { has: page.locator('> summary > .section-title', { hasText: name }) })
  for (const name of ['Export', 'Find duplicate titles', 'Check old titles from links']) {
    await expect(fold(name)).toBeVisible()
    await expect(fold(name)).not.toHaveAttribute('open', '')
  }
  await fold('Export').locator(':scope > summary').click()
  await expect(fold('Export')).toHaveAttribute('open', '')
  // The fold is saved from its toggle event, after the click returns.
  await page.waitForFunction(() => window.localStorage.getItem('baihe.section.library.tools.export') === '1')
  await page.reload()
  await expect(fold('Export')).toHaveAttribute('open', '')
  await expect(fold('Find duplicate titles')).not.toHaveAttribute('open', '')
})
