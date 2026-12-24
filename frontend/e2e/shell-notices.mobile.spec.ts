import { expect, test } from '@playwright/test'

import { expectTargetsAtLeast44, installHitArea } from './hitArea'
import { expectNoSidewaysScroll } from './mockHelpers'
import { bars, host, mockNotices, TEXT, type NoticeState } from './shellNoticesMocks'

// The app shell's notices on a phone: each wraps in full and stays short, and the others wait behind "+2 more".

test.beforeEach(async ({ page }) => installHitArea(page))

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

const ONE: [string, Partial<NoticeState>, string][] = [
  ['remote access warning', { remote: 'warn' }, TEXT.remoteWarn],
  ['remote access down', { remote: 'critical' }, TEXT.remoteCritical],
  ['backup failing', { backup: 'failing' }, TEXT.backup],
  ['backup on the same drive', { backup: 'same_drive' }, TEXT.sameDrive],
  ['spending near', { spend: 17 }, TEXT.spendNear],
  ['paid limit', { paidLimit: true }, TEXT.paidLimit],
]

for (const [name, state, text] of ONE) {
  test(`one notice (${name}) is at most 112px tall`, async ({ page }) => {
    const { unmocked } = await mockNotices(page, state)
    await page.goto('/')
    await expect(bars(page)).toContainText([text])
    expect((await bars(page).first().boundingBox())!.height).toBeLessThanOrEqual(112)
    await expect(host(page).getByRole('button', { name: /^Show / })).toHaveCount(0)
    await expectNoSidewaysScroll(page)
    expect(unmocked).toEqual([])
  })
}

test('three notices: one in full, 44px targets, and "+2 more" opens the rest', async ({ page }) => {
  const { unmocked } = await mockNotices(page, { remote: 'warn', backup: 'failing', spend: 17 })
  await page.goto('/')
  await expect(bars(page)).toContainText([TEXT.backup])
  await expectTargetsAtLeast44(host(page), 'a, button', { nonEmpty: true })
  await expectNoSidewaysScroll(page)
  await host(page).getByRole('button', { name: 'Show 2 more notices' }).tap()
  await expect(bars(page)).toContainText([TEXT.backup, TEXT.remoteWarn, TEXT.spendNear])
  await expectTargetsAtLeast44(host(page), 'a, button', { nonEmpty: true })
  await expectNoSidewaysScroll(page)
  await host(page).getByRole('button', { name: 'Dismiss backup notice' }).tap()
  await expect(bars(page)).toContainText([TEXT.remoteWarn, TEXT.spendNear])
  await host(page).getByRole('button', { name: 'Show fewer notices' }).tap()
  await expect(bars(page)).toContainText([TEXT.remoteWarn])
  expect(unmocked).toEqual([])
})

test('a closed notice wraps in the bell, with a 44px link', async ({ page }) => {
  const { unmocked } = await mockNotices(page, { remote: 'critical' })
  await page.goto('/')
  await host(page).getByRole('button', { name: 'Dismiss remote access notice' }).tap()
  await page.getByRole('button', { name: 'Alerts', exact: true }).tap()
  const panel = page.getByRole('region', { name: 'Recent alerts' })
  await expect(panel.getByRole('list', { name: 'Dismissed notices' }).getByRole('listitem')).toContainText([TEXT.remoteCritical])
  await expectTargetsAtLeast44(panel, 'a, button', { nonEmpty: true })
  expect(await panel.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0)
  await expectNoSidewaysScroll(page)
  expect(unmocked).toEqual([])
})
