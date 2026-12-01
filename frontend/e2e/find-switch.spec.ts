import { expect, test } from '@playwright/test'

import { mockAssistant } from './assistantMocks'

// Find & Add is one rail entry with two tabs (Add and Discover, the latter in Developer Mode). Browse, Updates and History are rail entries of their own,
// and each address lights its own entry only.
test('the Find & Add tabs move between Add and Discover, and Browse, Updates and History have their own entries', async ({ page }) => {
  // Discover's tab and the links to it show only with Developer Mode on.
  await mockAssistant(page, { developerMode: true })
  await page.goto('/#/discover')
  const rail = page.getByRole('navigation', { name: 'Main' })
  const tabs = page.getByRole('navigation', { name: 'Find & Add', exact: true })
  await expect(page.getByRole('heading', { level: 1, name: 'Find & Add' })).toBeVisible()
  await expect(rail.getByRole('link', { name: 'Find & Add' })).toHaveAttribute('aria-current', 'page')
  await expect(tabs.getByRole('link')).toHaveText(['Add', 'Discover'])
  await expect(tabs.getByRole('link', { name: 'Discover' })).toHaveAttribute('aria-current', 'page')

  await tabs.getByRole('link', { name: 'Add', exact: true }).click()
  await expect(page).toHaveURL(/#\/make-subtitles$/)
  await expect(tabs.getByRole('link', { name: 'Add', exact: true })).toHaveAttribute('aria-current', 'page')
  await expect(rail.getByRole('link', { name: 'Find & Add' })).toHaveAttribute('aria-current', 'page')

  for (const [entry, hash, heading] of [['Browse', '#/sources', 'Browse'], ['Updates', '#/updates', 'Updates'], ['History', '#/history', 'History']] as const) {
    await rail.getByRole('link', { name: entry, exact: true }).click()
    await expect(page).toHaveURL(new RegExp(`${hash}$`))
    await expect(page.getByRole('heading', { level: 1, name: heading })).toBeVisible()
    await expect(rail.getByRole('link', { name: entry, exact: true })).toHaveAttribute('aria-current', 'page')
    await expect(rail.locator('[aria-current="page"]')).toHaveCount(1)
  }

  // Browse's Paste a link still points to Discover.
  await rail.getByRole('link', { name: 'Browse', exact: true }).click()
  await page.getByRole('radio', { name: 'Paste a link' }).check()
  await page.getByRole('main').getByRole('link', { name: 'Discover', exact: true }).last().click()
  await expect(page).toHaveURL(/#\/discover$/)
})
