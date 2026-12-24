import { expect, test } from '@playwright/test'

import { expectNoSidewaysScroll } from './mockHelpers'
import { bars, host, mockNotices, TEXT } from './shellNoticesMocks'

// The app shell's notices (components/NoticeHost.tsx): one in full, the rest behind "+2 more", and those closed in the bell.

test.use({ viewport: { width: 1280, height: 800 } })

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test('three notices: the most urgent shows, "+2 more" opens the rest, and another page folds them again', async ({ page }) => {
  const { unmocked } = await mockNotices(page, { remote: 'warn', backup: 'failing', spend: 17 })
  await page.goto('/')
  const more = host(page).getByRole('button', { name: 'Show 2 more notices' })
  await expect(more).toHaveText('+2 more')
  await expect(more).toHaveAttribute('aria-expanded', 'false')
  await expect(bars(page)).toHaveText([new RegExp(TEXT.backup)])
  expect((await bars(page).first().boundingBox())!.height).toBeLessThanOrEqual(56)
  await expectNoSidewaysScroll(page)

  await more.click()
  const less = host(page).getByRole('button', { name: 'Show fewer notices' })
  await expect(less).toHaveText('Show less')
  await expect(less).toHaveAttribute('aria-expanded', 'true')
  await expect(less).toBeFocused()
  await expect(bars(page)).toContainText([TEXT.backup, TEXT.remoteWarn, TEXT.spendNear])
  await expectNoSidewaysScroll(page)

  await bars(page).nth(1).getByRole('link', { name: 'Diagnostics' }).click()
  await expect(page).toHaveURL(/#\/diagnostics$/)
  await expect(bars(page)).toContainText([TEXT.backup])
  await expect(more).toBeVisible()
  expect(unmocked).toEqual([])
})

test('closing a notice moves the focus to the next one, and to the page after the last', async ({ page }) => {
  const { unmocked } = await mockNotices(page, { remote: 'warn', backup: 'failing', spend: 17 })
  await page.goto('/')
  await host(page).getByRole('button', { name: 'Dismiss backup notice' }).click()
  await expect(bars(page)).toContainText([TEXT.remoteWarn])
  await expect(host(page).getByRole('button', { name: 'Show 1 more notice', exact: true })).toHaveText('+1 more')
  const closeRemote = host(page).getByRole('button', { name: 'Dismiss remote access notice' })
  await expect(closeRemote).toBeFocused()
  await closeRemote.press('Enter')
  await expect(bars(page)).toContainText([TEXT.spendNear])
  const closeSpend = host(page).getByRole('button', { name: 'Dismiss spending notice' })
  await expect(closeSpend).toBeFocused()
  // One notice left: nothing to open.
  await expect(host(page).getByRole('button', { name: /^Show / })).toHaveCount(0)
  await closeSpend.press('Enter')
  await expect(host(page)).toHaveCount(0)
  await expect(page.locator('#main-content')).toBeFocused()
  expect(unmocked).toEqual([])
})

test('a critical notice that arrives goes first, but not under the focus', async ({ page }) => {
  const { state, unmocked } = await mockNotices(page, { backup: 'failing', spend: 17 })
  await page.clock.install()
  await page.goto('/')
  const close = host(page).getByRole('button', { name: 'Dismiss backup notice' })
  // Jumping the clock while the spending figure is still loading times that read out, and its notice never comes.
  await expect(host(page).getByRole('button', { name: 'Show 1 more notice', exact: true })).toBeVisible()
  await close.focus()
  state.remote = 'critical'
  await page.clock.fastForward(5 * 60_000)
  const alert = host(page).getByRole('alert')
  await expect(alert).toContainText(TEXT.remoteCritical)
  await expect(bars(page)).toContainText([TEXT.backup, TEXT.remoteCritical])
  await expect(close).toBeFocused()
  await expect(host(page).getByRole('button', { name: 'Show 1 more notice', exact: true })).toBeVisible()

  await page.locator('#main-content').focus()
  await expect(bars(page)).toContainText([TEXT.remoteCritical])
  await expect(host(page).getByRole('button', { name: 'Show 2 more notices' })).toBeVisible()
  expect(unmocked).toEqual([])
})

test('every red notice shows without opening the rest', async ({ page }) => {
  const { unmocked } = await mockNotices(page, { remote: 'critical', backup: 'failing', spend: 21 })
  await page.goto('/')
  await expect(host(page).getByRole('button', { name: 'Show 1 more notice', exact: true })).toBeVisible()
  await expect(bars(page)).toContainText([TEXT.remoteCritical, TEXT.spendReached])
  expect(unmocked).toEqual([])
})

test('closed notices are listed in the bell while they apply', async ({ page }) => {
  const { state, unmocked } = await mockNotices(page, { remote: 'warn', backup: 'failing', spend: 17 })
  await page.clock.install()
  await page.goto('/')
  const bell = page.getByRole('button', { name: 'Alerts', exact: true })
  const closed = page.getByRole('list', { name: 'Dismissed notices' })
  await bell.click()
  await expect(page.getByRole('region', { name: 'Recent alerts' })).toBeVisible()
  await expect(closed).toHaveCount(0)
  await page.keyboard.press('Escape')

  await host(page).getByRole('button', { name: 'Show 2 more notices' }).click()
  await host(page).getByRole('button', { name: 'Dismiss remote access notice' }).click()
  await host(page).getByRole('button', { name: 'Dismiss backup notice' }).click()
  await expect(bars(page)).toContainText([TEXT.spendNear])
  // They were seen, so the bell counts nothing new.
  await expect(bell).toBeVisible()
  await bell.click()
  await expect(closed.getByRole('listitem')).toContainText([TEXT.backup, TEXT.remoteWarn])
  await closed.getByRole('link', { name: 'Backups' }).click()
  await expect(page).toHaveURL(/#\/library-tools\?tab=backup$/)
  await expect(closed).toHaveCount(0)

  // The remote access problem ends, and its line goes with it.
  state.remote = 'off'
  await page.clock.fastForward(5 * 60_000)
  await bell.click()
  await expect(closed.getByRole('listitem')).toContainText([TEXT.backup])

  // A reload brings a lasting backup problem back above the page, as before.
  await page.reload()
  await expect(bars(page)).toContainText([TEXT.backup])
  await bell.click()
  await expect(page.getByRole('region', { name: 'Recent alerts' })).toBeVisible()
  await expect(closed).toHaveCount(0)
  expect(unmocked).toEqual([])
})
