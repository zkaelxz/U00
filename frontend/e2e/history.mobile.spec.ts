import { expect, test } from '@playwright/test'

import { hitHeight, installHitArea } from './hitArea'
import { expectNoSidewaysScroll, json, mockAppShell } from './mockHelpers'

// Phone: the two history pages, Library History and Online's Recently read, fit the width with 44px targets.

const LONG = 'A rather long title that has to wrap on a phone screen'

test.beforeEach(async ({ page }) => {
  await installHitArea(page)
})

test('Library History and Recently read fit a phone, and Read online can be continued and cleared', async ({ page }) => {
  const unmocked = await mockAppShell(page)
  await page.route('**/api/library/history', (route) => json(route, { items: [
    { drama_id: 1, line_idx: 3, percent_complete: 40, accessed_at: new Date().toISOString().slice(0, 19), title_en: LONG, title_zh: null },
  ] }))
  await page.route('**/api/sources/search-cover**', (route) => route.abort())
  await page.addInitScript((title) => {
    if (sessionStorage.getItem('seeded')) return
    sessionStorage.setItem('seeded', '1')
    localStorage.setItem('baihe.pref.sources.readList.mangak/s1', JSON.stringify([{ id: 'c2', title: 'Chapter 2' }]))
    localStorage.setItem('baihe.pref.sources.lastRead.mangak/s1', JSON.stringify({ chapter: 'c2', page: 4, at: Date.now(), title, site: 'MangaK' }))
  }, LONG)

  await page.goto('/#/history')
  await expect(page.getByRole('region', { name: 'Today' }).getByText(LONG)).toBeVisible()
  await expectNoSidewaysScroll(page)

  await page.goto('/#/online-history')
  await expect(page.getByText('MangaK · Chapter 2, page 4')).toBeVisible()
  const resume = page.getByRole('link', { name: `Continue ${LONG}` }).last()
  await expect(resume).toHaveAttribute('href', '#/online/mangak/s1/c2?page=4')
  expect(await hitHeight(resume)).toBeGreaterThanOrEqual(44)
  await expectNoSidewaysScroll(page)

  await page.getByRole('button', { name: 'Clear Read online history' }).click()
  await page.getByRole('button', { name: 'Confirm clear Read online history' }).click()
  await expect(page.getByTestId('online-history-empty')).toBeVisible()
  await page.reload()
  await expect(page.getByTestId('online-history-empty')).toBeVisible()
  expect(unmocked).toEqual([])
})
