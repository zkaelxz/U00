import { expect, test, type Page } from '@playwright/test'

import { expectFilterAndEnter, expectHiddenItemNotListed, expectNoMatches, palette, paletteInput, searchButton } from './paletteHelpers'

// Ctrl+K quick search on a phone: the header button opens a full-width sheet.

const viaButton = (page: Page) => async () => {
  await searchButton(page).tap()
  await expect(palette(page)).toBeVisible()
}

test('the header button is 44px, opens a full-width sheet, and Enter goes to the page', async ({ page }) => {
  await page.goto('/#/translate')
  const box = (await searchButton(page).boundingBox())!
  expect(box.width).toBeGreaterThanOrEqual(44)
  expect(box.height).toBeGreaterThanOrEqual(44)
  const { scroll, client } = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth }))
  expect(scroll, 'page scrolls sideways').toBeLessThanOrEqual(client)
  await expect(page.locator('.app-header').getByRole('link', { name: 'Baihe Studio' })).toBeVisible()

  await viaButton(page)()
  const sheet = (await palette(page).boundingBox())!
  expect(sheet.width).toBeGreaterThanOrEqual(page.viewportSize()!.width - 1)
  const row = (await palette(page).getByRole('option').first().boundingBox())!
  expect(row.height).toBeGreaterThanOrEqual(48)
  await palette(page).getByRole('button', { name: 'Close search' }).tap()
  await expect(palette(page)).toBeHidden()
  await expect(searchButton(page)).toBeFocused()
  await expectFilterAndEnter(page, viaButton(page))
})

test('shows a no-matches state', async ({ page }) => {
  await expectNoMatches(page, viaButton(page))
})

test('a page hidden through Menu items is not listed', async ({ page }) => {
  await expectHiddenItemNotListed(page, viaButton(page))
  await expect(paletteInput(page)).toHaveCount(0)
})

test('at 390px the Library keeps its own search beside a 44px header icon, and "help" lists the Help page', async ({ page }) => {
  await page.goto('/#/library')
  await expect(page.getByRole('searchbox', { name: 'Search titles, people, tags and series' })).toBeVisible()
  const box = (await searchButton(page).boundingBox())!
  expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(44)
  await viaButton(page)()
  await paletteInput(page).fill('help')
  await expect(palette(page).getByRole('option').first()).toHaveText(/^Help\s*Page$/)
  // The first Esc empties a search field that has text; the next closes the sheet.
  await page.keyboard.press('Escape')
  await expect(paletteInput(page)).toHaveValue('')
  await page.keyboard.press('Escape')
  await expect(searchButton(page)).toBeFocused()
})

test('the header search fits without sideways scroll, down to 320px', async ({ page }) => {
  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 844 })
    for (const hash of ['#/library', '#/jobs', '#/settings', '#/drama/2']) {
      await page.goto(`/${hash}`)
      await expect(searchButton(page), `${hash} at ${width}`).toBeInViewport({ ratio: 1 })
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), `${hash} at ${width}`).toBe(true)
    }
  }
})
