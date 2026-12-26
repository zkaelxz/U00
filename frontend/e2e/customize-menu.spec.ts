import { expect, test } from '@playwright/test'

import { expectAddGone, expectLockedItemsCannotBeSwitchedOff, hideAddFromSettings } from './customizeMenu'
import { navLink, openSettingsGroups } from './settingsNav'

// Settings > Menu items on the wide screen (left rail), against the seeded API (auth off).

test('hiding Add removes it from the rail, the address still loads and the choice survives a reload', async ({ page }) => {
  await hideAddFromSettings(page)
  await expectAddGone(page)

  await page.goto('/#/make-subtitles')
  await expect(page.getByRole('heading', { level: 1, name: 'Add', exact: true })).toBeVisible()
  await page.reload()
  await expectAddGone(page)

  // Switching it back on restores the link.
  await page.goto('/#/settings')
  await openSettingsGroups(page, 'My account and look')
  await page.getByRole('region', { name: 'Menu items' }).getByRole('switch', { name: 'Add', exact: true }).click()
  await expect(navLink(page, 'Add')).toBeVisible()
})

test('Library and Settings are listed but locked on', async ({ page }) => {
  await expectLockedItemsCannotBeSwitchedOff(page)
})
