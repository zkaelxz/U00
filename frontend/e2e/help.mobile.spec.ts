import { expect, test } from './fixtures'

// A phone has no Ctrl+K: Help is reached from the menu, and a section fits the screen.

test('phone: the menu opens Help, and a guide section does not scroll sideways', async ({ page }) => {
  await page.goto('/#/translate')
  await page.getByRole('button', { name: 'More', exact: true }).tap()
  await page.locator('.nav-drawer-help').tap()
  await expect(page).toHaveURL(/#\/help$/)
  await expect(page.getByRole('heading', { level: 1, name: 'Help' })).toBeVisible()

  await page.getByRole('searchbox', { name: 'Search the guide' }).fill('translation engines')
  await page.getByRole('region', { name: 'Search results' }).getByRole('link', { name: 'Translation engines', exact: true }).tap()
  await expect(page.getByRole('heading', { level: 1, name: 'Translation engines' })).toBeVisible()
  // The engine table is the widest thing in the guide; it scrolls inside its own box.
  await expect(page.locator('.help-text table')).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true)
})
