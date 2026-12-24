import { expect, test, type Page } from '@playwright/test'

import { TRACKED, mockAccess, openProxy } from './sourcesAccessMocks'
import { mockSources, openManage } from './sourcesMocks'
import { installHitArea, expectTargetsAtLeast44 } from './hitArea'
import { expectNoSidewaysScroll } from './mockHelpers'

test.beforeEach(async ({ page }) => {
  await installHitArea(page)
})

// Phone project (390x844, touch): Check now, a tracked series' options, a source's sign-in and tier tests, and the
// proxy field.

async function tallTargets(page: Page, root: string) {
  await expectTargetsAtLeast44(
    page.locator(root),
    'button:not(.field-help-btn), .btn, select, input[type="url"], .toggle-list .field-item',
  )
}

test('phone: check now and a tracked series’ options fit, 44 px targets', async ({ page }) => {
  const s = await mockSources(page, { tracked: TRACKED })
  await mockAccess(page, s)
  await page.goto('/#/updates')
  const news = page.getByRole('main')
  await news.getByRole('button', { name: 'Check now' }).click()
  await expect(news.getByText('Checked 1 series · 1 new chapter.')).toBeVisible({ timeout: 15_000 })
  await expectNoSidewaysScroll(page)
  await tallTargets(page, '.page-shell-body')
  await page.getByRole('link', { name: '1 tracked series', exact: true }).click()
  await tallTargets(page, '.following-group')
  await page.getByRole('button', { name: 'Options for Heaven Book 1' }).click()
  await expect(page.getByRole('combobox', { name: 'Auto-import into' })).toBeEnabled()
  await expectNoSidewaysScroll(page)
  await tallTargets(page, 'dialog.sheet[open]')
  expect(s.unmocked).toEqual([])
})

test('phone: sign-in, tier tests and proxy in the source card', async ({ page }) => {
  const s = await mockSources(page)
  await mockAccess(page, s)
  const settings = await openManage(page)
  const card = settings.locator('ul.source-cards > li').nth(1)
  await card.getByRole('button', { name: 'Details: Beta Novels' }).click()
  const access = settings.getByRole('group', { name: 'Access tests and sign-in: Beta Novels' })
  await access.getByRole('textbox', { name: 'Page on this site' }).fill('https://beta.example/book/1')
  await access.getByRole('button', { name: 'Static' }).click()
  await expect(access.getByText('Static: works.')).toBeVisible({ timeout: 15_000 })
  await expectNoSidewaysScroll(page)
  await tallTargets(page, '.source-access')
  await page.goto('/#/sources/manage?tab=network')
  await openProxy(page)
  await tallTargets(page, '.sources-proxy')
  await expectNoSidewaysScroll(page)
  await page.screenshot({ path: 'test-results/sources-access-phone.png', fullPage: true })
  expect(s.unmocked).toEqual([])
})
