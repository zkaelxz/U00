import {  } from '@playwright/test'

import { expect, test } from './fixtures'
import { expectNoSidewaysScroll, openLibraryFilters, openLibraryView } from './mockHelpers'

// Phone chrome (390x844, touch), against the seeded API (auth off): the
// compact app header and the Reader's phone header with a long title.

test('phone header: Report a problem is a 44px button in the More menu, not on the title row', async ({ page }) => {
  await page.goto('/#/library')
  await expect(page.locator('.app-header').getByRole('button', { name: 'Report a problem' })).toBeHidden()
  await page.getByRole('button', { name: 'More', exact: true }).tap()
  const report = page.getByRole('dialog', { name: 'Main menu' }).getByRole('button', { name: 'Report a problem' })
  await expect(report).toBeVisible()
  const box = (await report.boundingBox())!
  expect(box.height).toBeGreaterThanOrEqual(44)
  await page.keyboard.press('Escape')
  await expect(page.getByRole('navigation', { name: 'Quick' })).toBeVisible()
  await expect(page.getByRole('navigation', { name: 'Main' })).toHaveCount(0)
  await expectNoSidewaysScroll(page)
})

test('Reader on a phone: a long title does not push the page sideways', async ({ page }) => {
  const long = 'The Scum Villain’s Self-Saving System and Its Very Long Subtitle That Never Ends'
  await page.route('**/api/library/dramas/2', async (route) => {
    const res = await route.fetch()
    const body = await res.json()
    await route.fulfill({ response: res, json: { ...body, title_en: long } })
  })
  await page.goto('/#/read/2')
  await expect(page.locator('.reader-title')).toHaveText(long)
  await expectNoSidewaysScroll(page)
  const aa = (await page.getByRole('button', { name: /Aa|Reading settings/ }).first().boundingBox())!
  expect(aa.x + aa.width).toBeLessThanOrEqual(390)
})

test('Library at 360px: the title and the choices in Filters and View never break inside a word', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 })
  await page.goto('/#/library')
  await expect(page.locator('.page-title')).toHaveText('Library')
  // Rendered lines of each label, counted from the text's own boxes.
  const lines = () => page.locator('.page-title, .segmented span').evaluateAll((els) =>
    els.map((el) => {
      const range = document.createRange()
      range.selectNodeContents(el)
      return new Set([...range.getClientRects()].map((r) => Math.round(r.top))).size
    }))
  await expect((await openLibraryFilters(page)).locator('.segmented span')).toHaveText(['Titles', 'Lines'])
  expect(await lines()).toEqual([1, 1, 1])
  await expectNoSidewaysScroll(page)
  await page.keyboard.press('Escape')
  await expect((await openLibraryView(page)).locator('.segmented span')).toHaveText(['Cards', 'Covers', 'None', 'Series', 'Media type', 'Status'])
  expect(await lines()).toEqual([1, 1, 1, 1, 1, 1, 1])
  await expectNoSidewaysScroll(page)
})
