import { expect, test } from '@playwright/test'

import { SCREENS, followRow, mockLive, openLive } from './liveMocks'
import { expectNoSidewaysScroll } from './mockHelpers'

// Phone project (390x844, touch): the Followed channels card fits the
// screen and its controls are 44px targets.

test('followed channels on a phone: no sideways scroll, 44px targets', async ({ page }) => {
  const m = await mockLive(page)
  m.follows.items = [
    followRow(1, { channel_name: 'A channel with a rather long display name that has to wrap on a phone', state: 'live', last_status: 'Live now · not started: another Live session is running', live_now: true, stream_title: 'A long stream title that also has to wrap on a narrow phone screen', last_checked_at: Date.now() / 1000 }),
    followRow(2, { channel: 'channel/UC' + 'x'.repeat(22), channel_name: '', state: 'error', last_status: 'YouTube asked for a sign-in check.', mode: 'auto', auto_check: true, last_checked_at: Date.now() / 1000 - 4000 }),
  ]
  const live = await openLive(page)
  await expect(live.getByTestId('live-follow-row')).toHaveCount(2)
  // Each tap renames its button, so the first still-closed row is tapped each time.
  await live.getByRole('button', { name: /show details/ }).first().tap()
  await live.getByRole('button', { name: /show details/ }).first().tap()
  // The hourly help is a tap away, not a hover tooltip.
  await live.getByRole('button', { name: /Check .* every hour/ }).first().tap()
  await expect(live.getByText(/Off \(default\): checked only when you press/).first()).toBeVisible()
  await expectNoSidewaysScroll(page)
  // A row's .btn-sm keeps its 32px box; its ::after widens the tap area to 44px
  // (index.css). A switch is checked by its own size test in live.mobile.spec.ts.
  const small = await live.locator('.live-follows').locator('button:not(.link, .field-help-btn, .btn-sm, .toggle), select, input')
    .evaluateAll((els) => els.filter((e) => (e as HTMLElement).offsetParent !== null)
      .map((e) => ({ h: e.getBoundingClientRect().height, what: e.getAttribute('aria-label') ?? e.textContent }))
      .filter((x) => x.h < 44))
  expect(small).toEqual([])
  const rowButtons = await live.locator('.live-follow-row .btn-sm').evaluateAll((els) =>
    els.map((e) => getComputedStyle(e, '::after').position))
  expect(rowButtons.length).toBeGreaterThan(0)
  expect(rowButtons.every((p) => p === 'absolute')).toBe(true)
  await page.screenshot({ path: `${SCREENS}/follows-phone.png`, fullPage: true })
  expect(m.unmocked).toEqual([])
})

test('followed channels on a phone fold into one row while none is live', async ({ page }) => {
  const m = await mockLive(page)
  m.follows.items = [followRow(1, { channel_name: 'Quiet channel' })]
  const live = await openLive(page)
  const row = live.getByTestId('live-follow-row')
  await expect(row).toBeHidden()
  await live.getByText('Followed channels', { exact: true }).tap()
  await expect(row).toBeVisible()
  expect(m.unmocked).toEqual([])
})
