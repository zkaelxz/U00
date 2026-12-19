import type { Page } from '@playwright/test'

import { expect, test } from './fixtures'
import { guardWrites } from './mockHelpers'

// A phone's ⋯ keeps the bottom sheet: the verdicts lead, Delete ends it, every row is a thumb's height and no key
// hint is drawn (a touch screen has no keyboard). Lines are mocked, so nothing is written.

const line = (id: number) => ({
  id, idx: id - 1, start: id * 2, end: id * 2 + 1.5, zh: `第${id}句`, en: `Line ${id}`, speaker: null,
  speaker_manual: false, sfx: false, flag: id === 2 ? 'uncertain' : null, flag_note: id === 2 ? 'check' : null,
  dub_filename: null, lang: null, confidence: null, reviewed: false, mark: null,
})

async function openSheet(page: Page) {
  const lines = [1, 2, 3].map(line)
  await guardWrites(page)
  await page.route('**/api/review/dramas/3/lines?*', (route) =>
    route.fulfill({ json: { lines, page: 1, page_size: 40, total: lines.length, flagged_count: 1, untranslated_count: 0 } }))
  await page.goto('/#/drama/3/review')
  const row = page.locator('.review-line[data-line-id="2"]')
  await row.locator('.review-zh').tap()
  await expect(row).toHaveAttribute('aria-current', 'true')
  await row.getByRole('button', { name: 'More actions for line 2' }).tap()
  return page.getByRole('dialog', { name: 'Line #2' })
}

test('the sheet leads with Mark checked and Mark wrong in view, ends with Delete, and every row is 44px or taller', async ({ page }) => {
  const sheet = await openSheet(page)
  const rows = sheet.locator('.sheet-menu > li > button')
  await expect(rows.nth(0)).toHaveText('Mark checked')
  await expect(rows.nth(1)).toHaveText('Mark wrong')
  await expect(rows.last()).toHaveText('Delete line…')
  // In view as the sheet opens, without scrolling it.
  expect(await sheet.evaluate((el) => el.scrollTop)).toBe(0)
  await expect(rows.nth(0)).toBeInViewport({ ratio: 1 })
  for (const h of await rows.evaluateAll((els) => els.map((e) => e.getBoundingClientRect().height))) expect(h).toBeGreaterThanOrEqual(44)
  await expect(sheet.locator('.key-hint').first()).toBeHidden()
  if (process.env.SHOT_DIR) await page.screenshot({ path: `${process.env.SHOT_DIR}/line-sheet-390.png` })
})
