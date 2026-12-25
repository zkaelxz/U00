import { expect, test } from './fixtures'

// "Open folder" on a title: the title page and the Library details sheet call
// the real PC-only route with only the title id (the e2e server stubs out the
// file manager itself); from another device the button is not shown.

test('Open folder on the title page and in Library details reaches the real route', async ({ page }) => {
  await page.goto('/#/drama/3')
  await expect(page.getByTestId('drama-title')).toHaveText('Signal')
  const fromTitle = page.waitForResponse((r) => r.url().endsWith('/api/dramas/3/folder/open'))
  await page.locator('.ws-more-menu > summary').click()
  await page.getByRole('button', { name: 'Open folder' }).click()
  const r1 = await fromTitle
  expect(r1.request().method()).toBe('POST')
  expect(r1.status()).toBe(200)
  expect(await r1.json()).toEqual({ opened: true, folder: null })
  await expect(page.getByRole('alert')).toHaveCount(0)

  await page.goto('/#/library')
  await page.getByRole('button', { name: 'Details: Signal' }).click()
  const fromDetails = page.waitForResponse((r) => r.url().endsWith('/api/dramas/3/folder/open'))
  await page.getByRole('dialog', { name: 'Signal' }).getByRole('button', { name: 'Open folder' }).click()
  expect((await fromDetails).status()).toBe(200)
})

test('from another device the title has no Open folder button', async ({ page }) => {
  await page.route(/\/api\/meta$/, (route) =>
    route.fulfill({ json: { app: 'Baihe Studio', api_version: '0.1', environment: 'test', local: false } }))
  await page.goto('/#/drama/3')
  await expect(page.getByTestId('drama-title')).toHaveText('Signal')
  await page.locator('.ws-more-menu > summary').click()
  await expect(page.getByRole('link', { name: 'Read' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Open folder' })).toHaveCount(0)
})

test('under a background service Open folder shows the folder path to copy, in the Simple view too', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  await page.route(/\/api\/dramas\/3\/folder\/open$/, (route) =>
    route.fulfill({ json: { opened: false, folder: 'D:\\Baihe\\library\\dramas\\3' } }))
  await page.goto('/#/drama/3')
  await expect(page.getByTestId('drama-title')).toHaveText('Signal')
  await page.locator('.ws-more-menu > summary').click()
  await page.getByRole('button', { name: 'Open folder' }).click()
  await expect(page.getByLabel('Folder path')).toHaveValue('D:\\Baihe\\library\\dramas\\3')
  // The path is drawn in More's menu, so that press leaves the menu open.
  await page.getByRole('button', { name: 'Copy path' }).click()
  await expect(page.getByRole('button', { name: 'Copied' })).toBeVisible()
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('D:\\Baihe\\library\\dramas\\3')

  await page.getByRole('radio', { name: 'Guided', exact: true }).check()
  await expect(page.getByRole('navigation', { name: 'Stages' })).toHaveCount(0)
  // In Simple, Open folder is under the head's ⋯ menu (Title actions), in its Manage group.
  await page.locator('.title-home-head summary[aria-label="Title actions"]').click()
  await page.getByRole('button', { name: 'Open folder' }).click()
  await expect(page.getByLabel('Folder path')).toHaveValue('D:\\Baihe\\library\\dramas\\3')
  const notice = (await page.getByRole('status').filter({ hasText: 'Open this folder yourself' }).boundingBox())!
  expect(notice.x).toBeGreaterThanOrEqual(0)
  expect(notice.x + notice.width).toBeLessThanOrEqual(page.viewportSize()!.width)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true)
})
