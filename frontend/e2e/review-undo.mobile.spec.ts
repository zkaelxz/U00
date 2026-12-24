import { expect, test } from '@playwright/test'

import { editEnglishBehindTheUi, openReview, rows, seedLines, splitSecondLine, zhTexts } from './reviewUndo'

// Phone: the Undo notice fits 390 px, its buttons are 44 px touch targets, and it works.

test.beforeEach(() => seedLines())

test('phone: split, Undo is a 44 px target inside the screen, and restores the lines', async ({ page }) => {
  await openReview(page, 3)
  await splitSecondLine(page)
  const notice = page.getByTestId('undo-notice')
  await expect(notice).toBeVisible()
  const undo = notice.getByRole('button', { name: 'Undo' })
  const dismiss = notice.getByRole('button', { name: 'Dismiss' })
  for (const b of [undo, dismiss]) {
    const box = (await b.boundingBox())!
    expect(box.height).toBeGreaterThanOrEqual(44)
    expect(box.width).toBeGreaterThanOrEqual(44)
  }
  const nb = (await notice.boundingBox())!
  expect(nb.x).toBeGreaterThanOrEqual(0)
  expect(nb.x + nb.width).toBeLessThanOrEqual(390)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)

  await undo.tap()
  await expect(rows(page)).toHaveCount(3)
  expect(await zhTexts(page)).toEqual(['你好', '再见朋友', '谢谢'])
})

test("phone: a refused Undo says so over the line bar, clear of its buttons, and its Line history unfolds the tools there", async ({ page }) => {
  await openReview(page, 3)
  await splitSecondLine(page)
  editEnglishBehindTheUi('你好', 'Changed elsewhere')
  await page.getByTestId('undo-notice').getByRole('button', { name: 'Undo' }).tap()
  const refused = page.getByRole('status').filter({ hasText: 'The lines changed since.' })
  await expect(refused).toBeInViewport({ ratio: 1 })
  const covered = await page.getByRole('toolbar', { name: 'Line actions' }).getByRole('button').evaluateAll((bs) => bs.filter((b) => {
    const r = b.getBoundingClientRect()
    return !b.contains(document.elementFromPoint(r.left + r.width / 2, r.top + 2))
  }).map((b) => b.textContent))
  expect(covered).toEqual([])
  await refused.getByRole('button', { name: 'Line history' }).tap()
  await expect(page.getByRole('heading', { name: 'Line history' })).toBeInViewport({ ratio: 1 })
})
