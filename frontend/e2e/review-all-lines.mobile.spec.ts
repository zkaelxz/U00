import AxeBuilder from '@axe-core/playwright'

import { clearCheckLines, seedCheckLines } from './compareSelectedHelpers'
import { expectNoSidewaysScroll } from './mockHelpers'
import { expect, test } from './fixtures'

// Guided Review at phone width: the steps panel switches the queue to All and back without Search. Title 3 gets 100
// lines; three of them need a look (#24, #7 and #12, in that order).

test.afterAll(() => clearCheckLines(3))

test('the steps panel opens All lines in two taps and Back to the check returns to the same card', async ({ page }) => {
  seedCheckLines({ count: 100 })
  await page.addInitScript(() => localStorage.setItem('baihe.pref.title.view', '"simple"'))
  await page.goto('/#/drama/3/review')
  const position = page.getByTestId('queue-position')
  const cards = page.locator('.review-line')
  const bar = page.getByRole('toolbar', { name: 'Line actions' })
  const steps = page.locator('.steps-fold-toggle')
  await expect(position).toHaveText('1 of 3 to look at')
  await bar.getByRole('button', { name: 'Skip for now' }).tap()
  await expect(position).toHaveText('2 of 3 to look at')
  await expect(cards.locator('.review-idx')).toHaveText('Line 7')

  await steps.tap()
  const all = page.getByRole('button', { name: 'All lines (100)' })
  expect((await all.boundingBox())?.height).toBeGreaterThanOrEqual(44)
  await all.tap()
  await expect(position).toHaveCount(0)
  await expect.poll(() => cards.count()).toBeGreaterThan(1)
  await expect(steps).toBeFocused()
  await expect(page.getByRole('searchbox')).toHaveCount(0)
  // The panel's row is the one way back: no Check the 3 lines button sits above the list.
  await expect(page.getByRole('button', { name: 'Check the 3 lines', exact: true })).toHaveCount(0)
  await expect(bar).toBeVisible()
  await expectNoSidewaysScroll(page)

  await steps.tap()
  const back = page.getByRole('button', { name: 'Back to the check' })
  await expect(back).toBeVisible()
  // Back to the check is the panel's only way to the queue: the Check button is left out beside it.
  await expect(page.getByRole('button', { name: 'Check the 3 lines', exact: true })).toHaveCount(0)
  expect((await back.boundingBox())?.height).toBeGreaterThanOrEqual(44)
  const { violations } = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .disableRules(['color-contrast']).analyze()
  expect(violations).toEqual([])
  await back.tap()
  await expect(position).toHaveText('2 of 3 to look at')
  await expect(cards.locator('.review-idx')).toHaveText('Line 7')
  await expect(bar.getByRole('button', { name: /^Looks right/ })).toBeVisible()
  await expectNoSidewaysScroll(page)

  // More → Search still shows All with its search box focused.
  await page.locator('.title-top-more').tap()
  await page.getByRole('button', { name: 'Search', exact: true }).tap()
  await expect(page.getByRole('searchbox')).toBeFocused()
})
