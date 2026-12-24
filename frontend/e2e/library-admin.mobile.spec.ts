import { expect, test, type Page } from '@playwright/test'
import { expectNoSidewaysScroll } from './mockHelpers'

// Phone project (390x844, touch; the file name matches /mobile\.spec\.ts/):
// Library select mode and its bottom bar. Read-only on the seeded library.

async function heights(page: Page, selector: string) {
  return page.locator(selector).evaluateAll((els) =>
    els.filter((e) => (e as HTMLElement).offsetParent !== null)
      .map((e) => ({ h: e.getBoundingClientRect().height, text: (e.textContent ?? '').trim().slice(0, 30) })))
}

test('Library select mode: tap-to-select cards, bottom bar, no overflow', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('drama-count')).toHaveText('3 titles')
  await page.getByRole('button', { name: 'Select', exact: true }).click()

  // Tapping a card toggles it; titles are not links in select mode.
  await page.locator('.drama-grid li', { hasText: 'Signal' }).click()
  await page.locator('.drama-grid li', { hasText: 'Heaven Official' }).click()
  const bar = page.getByRole('region', { name: 'Selection' })
  await expect(bar.getByTestId('selected-count')).toHaveText('2 selected')
  await expect(page).toHaveURL(/\/$|#\/?$/)

  await expect(page.locator('.drama-grid li', { hasText: 'Signal' })).toHaveClass(/selected/)
  for (const { h, text } of await heights(page, '.selection-bar button')) expect(h, text).toBeGreaterThanOrEqual(44)
  expect((await bar.boundingBox())!.height).toBeLessThanOrEqual(64)
  await expectNoSidewaysScroll(page)

  // The bar is in the flow after the list (sticky only while the list scrolls
  // under it), so scrolling on always uncovers the last card.
  const last = page.locator('.drama-grid li').last()
  await last.evaluate((e) => e.scrollIntoView({ block: 'center' }))
  const lastBox = await last.boundingBox()
  const barBox = await bar.boundingBox()
  expect(lastBox && barBox && lastBox.y + lastBox.height <= barBox.y + 1).toBeTruthy()

  // Every action is in one sheet, Delete… last and fully on screen once scrolled to.
  const actions = bar.getByRole('button', { name: 'Actions', exact: true })
  const sheet = page.getByRole('dialog', { name: 'Actions for 2 titles' })
  await actions.tap()
  for (const { h, text } of await heights(page, '.bar-sheet .btn, .bar-sheet select')) expect(h, text).toBeGreaterThanOrEqual(44)
  await expect(sheet.getByRole('button', { name: 'Translate 1' })).toBeVisible()
  await expect(sheet.getByRole('button', { name: 'Add 2 to queue' })).toBeVisible()
  await expectNoSidewaysScroll(page)
  const del = sheet.getByRole('button', { name: 'Delete…' })
  await del.scrollIntoViewIfNeeded()
  await expect(del).toBeInViewport({ ratio: 1 })

  // Esc closes it and returns focus to Actions; a tap outside closes it too.
  await page.keyboard.press('Escape')
  await expect(sheet).toBeHidden()
  await expect(actions).toBeFocused()
  await actions.tap()
  await expect(sheet).toBeVisible()
  await page.touchscreen.tap(195, 20)
  await expect(sheet).toBeHidden()

  // The queue fields are in the same sheet, so the reason's link goes to them.
  await actions.tap()
  await sheet.getByRole('button', { name: 'Add to queue instead' }).tap()
  await expect(sheet.getByRole('combobox', { name: 'Step' })).toBeFocused()

  // A status pick closes the sheet and is asked about in the bar.
  await sheet.getByRole('combobox', { name: 'Set status' }).selectOption('exported')
  await expect(sheet).toBeHidden()
  const question = bar.getByRole('alertdialog', { name: 'Confirm status change' })
  await expect(question).toContainText('Set 2 titles to Exported?')
  await question.getByRole('button', { name: 'Cancel' }).tap()
  await expect(question).toHaveCount(0)

  // Delete… closes the sheet and focuses the typed-word input.
  await actions.tap()
  await del.tap()
  await expect(sheet).toBeHidden()
  await expect(bar.getByLabel(/Type DELETE to confirm/)).toBeFocused()
  await bar.getByRole('button', { name: 'Cancel' }).click()

  await page.getByRole('button', { name: 'Select all' }).click()
  await expect(bar.getByTestId('selected-count')).toHaveText('3 selected')

  await bar.getByRole('button', { name: 'Done' }).click()
  await expect(page.getByRole('region', { name: 'Selection' })).toHaveCount(0)
  await expect(page.getByRole('link', { name: 'Signal', exact: true })).toBeVisible()
})
