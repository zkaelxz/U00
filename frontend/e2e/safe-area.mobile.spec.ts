import type { Locator, Page } from '@playwright/test'

import { clearCheckLines, seedCheckLines } from './compareSelectedHelpers'
import { expect, test } from './fixtures'

// The page is drawn to the edges of a phone's screen, under its notch, round corners and home bar, so nothing to press may
// sit there. Chromium has none of those: the DevTools override stands in for a phone that reports them.

test.afterAll(() => clearCheckLines(3))

const HOME_BAR = 34
const NOTCH = 47

async function withEdges(page: Page, insets: { side?: number; bottom?: number }) {
  const cdp = await page.context().newCDPSession(page)
  await cdp.send('Emulation.setSafeAreaInsetsOverride', { insets: { top: 0, left: insets.side ?? 0, right: insets.side ?? 0, bottom: insets.bottom ?? 0 } })
}

async function boxes(controls: Locator) {
  await expect(controls.first()).toBeVisible()
  const all = await controls.evaluateAll((els) => els.filter((e) => e.checkVisibility()).map((e) => {
    const { left, right, bottom } = e.getBoundingClientRect()
    return { name: (e.getAttribute('aria-label') ?? e.textContent ?? '').trim().slice(0, 30), left, right, bottom }
  }))
  expect(all.length).toBeGreaterThan(0)
  return all
}

async function expectAboveHomeBar(page: Page, controls: Locator) {
  const limit = page.viewportSize()!.height - HOME_BAR
  for (const { name, bottom } of await boxes(controls)) expect(bottom, name).toBeLessThanOrEqual(limit)
}

async function expectClearOfNotch(page: Page, controls: Locator) {
  const limit = page.viewportSize()!.width - NOTCH
  for (const { name, left, right } of await boxes(controls)) {
    expect(left, name).toBeGreaterThanOrEqual(NOTCH)
    expect(right, name).toBeLessThanOrEqual(limit)
  }
}

test('upright: the bottom menu, a sheet\'s buttons and Review\'s bar stay above the home bar', async ({ page }) => {
  await withEdges(page, { bottom: HOME_BAR })
  await page.goto('/#/library')
  // Without this a phone reports every edge as 0 and none of the room below is ever made.
  await expect(page.locator('meta[name="viewport"]')).toHaveAttribute('content', /viewport-fit=cover/)
  await expectAboveHomeBar(page, page.getByRole('navigation', { name: 'Quick' }).locator('a, button'))

  await page.locator('.drama-grid li', { hasText: 'Signal' }).getByRole('button', { name: 'Details' }).tap()
  const actions = page.getByRole('dialog').locator('.drama-detail-actions')
  await expectAboveHomeBar(page, actions.locator('.btn'))
  await page.keyboard.press('Escape')

  seedCheckLines({ count: 30 })
  await page.goto('/#/drama/3/review')
  await expectAboveHomeBar(page, page.getByRole('toolbar', { name: 'Line actions' }).getByRole('button'))
})

test('sideways: the side menu, the header and the Library stay clear of the notch', async ({ page }) => {
  await page.setViewportSize({ width: 844, height: 390 })
  await withEdges(page, { side: NOTCH })
  await page.goto('/#/library')
  await expect(page.getByTestId('drama-count')).toHaveText('3 titles')
  const menu = page.locator('.app-rail')
  await expectClearOfNotch(page, menu.locator('a, button'))
  await expectClearOfNotch(page, page.locator('.app-header :is(a, button, summary)'))
  await expectClearOfNotch(page, page.locator('main :is(a, button)'))

  await page.getByRole('button', { name: 'Select', exact: true }).tap()
  await page.locator('.drama-grid li', { hasText: 'Signal' }).tap()
  await expectClearOfNotch(page, page.getByRole('region', { name: 'Selection' }))

  await menu.getByRole('button', { name: 'Menu', exact: true }).tap()
  await expectClearOfNotch(page, page.getByRole('dialog', { name: 'Main menu' }).locator('a'))
})
