import { expect, test } from './fixtures'

// Phone project (390x844, touch): the app header and the Workspace
// header keep to a few compact rows so the stage content starts high.

const progress = {
  drama_id: 1, stage_index: 3, stage: 'translate', line_count: 12, untranslated_count: 2,
  flagged_count: 1, has_audio: true, has_dub_track: false, exported: false,
  stages: [
    { key: 'source', state: 'done' }, { key: 'translate', state: 'current' }, { key: 'review', state: 'pending' },
    { key: 'export', state: 'pending' },
  ],
}

test('the header is one slim row and the drawer lists the pages, each link 44px tall and on screen', async ({ page }) => {
  await page.goto('/#/drama/1/source')
  const header = (await page.locator('.app-header').boundingBox())!
  // Brand, Menu, Jobs, bell, report, theme and account in one row: no 3 by 2 nav grid under them.
  expect(header.height, 'header height').toBeLessThanOrEqual(72)
  await page.getByRole('button', { name: /^(Menu|More)$/ }).tap()
  const links = page.getByRole('dialog', { name: 'Main menu' }).getByRole('navigation', { name: 'Main' }).getByRole('link')
  await expect(links.first()).toBeVisible()
  const texts = (await links.allTextContents()).map((t) => t.trim())
  expect(texts).toEqual(expect.arrayContaining(['Library', 'Text', 'Add', 'Live']))
  const settings = page.getByRole('dialog', { name: 'Main menu' }).getByRole('link', { name: 'Settings', exact: true })
  expect((await settings.boundingBox())!.height).toBeGreaterThanOrEqual(44)
  const boxes = await links.evaluateAll((els) => els.map((e) => { const r = e.getBoundingClientRect(); return { left: r.left, right: r.right, h: r.height } }))
  for (const b of boxes) {
    expect(b.h).toBeGreaterThanOrEqual(44)
    expect(b.left).toBeGreaterThanOrEqual(0)
    expect(b.right).toBeLessThanOrEqual(390)
  }
})

test('Workspace header on a phone: a 44px back button and the title; media and line count are hidden, Read is a full-height secondary button in the Title actions sheet', async ({ page }) => {
  await page.route('**/api/workflow/dramas/1/progress', (route) => route.fulfill({ json: progress }))
  await page.goto('/#/drama/1/translate')
  const header = page.locator('.workspace-header')
  const back = header.getByRole('link', { name: 'Back to Library' })
  await expect(back).toBeVisible()
  const backBox = (await back.boundingBox())!
  expect(backBox.width).toBeGreaterThanOrEqual(44)
  expect(backBox.height).toBeGreaterThanOrEqual(44)
  await expect(back.locator('.ws-back-text')).toBeHidden()
  await expect(header.locator('.ws-media')).toBeHidden()
  await expect(header.getByTestId('stage-counts')).toBeHidden()
  await expect(page.locator('.workspace > .ws-actions')).toHaveCount(0)
  await header.getByRole('button', { name: 'Title actions' }).tap()
  const read = page.locator('.ws-actions').getByRole('link', { name: 'Read', exact: true })
  await expect(read).toBeVisible()
  await expect(read).toHaveClass(/btn-secondary/)
  const readBox = (await read.boundingBox())!
  expect(readBox.height).toBeGreaterThanOrEqual(44)
  expect(readBox.x + readBox.width).toBeLessThanOrEqual(page.viewportSize()!.width)
  await page.getByRole('button', { name: 'Close' }).tap()
  // The title shares the back button's row.
  const title = (await header.getByTestId('drama-title').boundingBox())!
  expect(title.y).toBeLessThan(backBox.y + backBox.height)
  // The stepper is four columns with the marks, and a second line that is the count where there is one, else the state in words.
  await expect(page.locator('nav.stage-tabs .stage-mark').first()).toBeVisible()
  const nav = page.getByRole('navigation', { name: 'Stages' })
  expect((await nav.evaluate((el) => getComputedStyle(el).gridTemplateColumns)).split(' ')).toHaveLength(4)
  await expect(nav.locator('a[href$="/translate"] .stage-count')).toContainText('2 left')
  await expect(nav.locator('a[href$="/translate"] .stage-state')).toBeHidden()
  await expect(nav.locator('a[href$="/source"] .stage-state')).toHaveText('Done')
  await expect(nav.locator('a[href$="/export"] .stage-state')).toHaveText('To do')
  await expect(page.getByTestId('stage-state')).toHaveCount(0)
})

test('at 360px the Title actions sheet fits the width and no action row sits above the stage', async ({ page }) => {
  await page.route('**/api/workflow/dramas/1/progress', (route) => route.fulfill({ json: progress }))
  await page.setViewportSize({ width: 360, height: 780 })
  await page.goto('/#/drama/1/translate')
  await expect(page.locator('.workspace > .ws-actions')).toHaveCount(0)
  await page.getByRole('button', { name: 'Title actions' }).tap()
  const read = page.locator('.ws-actions').getByRole('link', { name: 'Read', exact: true })
  const box = (await read.boundingBox())!
  expect(box.height).toBeGreaterThanOrEqual(44)
  expect(box.x + box.width).toBeLessThanOrEqual(360)
  const { scroll, client } = await page.evaluate(() => ({
    scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth,
  }))
  expect(scroll, 'page scrolls sideways').toBeLessThanOrEqual(client)
})

test('on Review the Title actions button is there too, and its sheet holds the Guided / All tools switch', async ({ page }) => {
  await page.goto('/#/drama/1/review')
  const more = page.locator('.workspace-header').getByRole('button', { name: 'Title actions' })
  await expect(more).toBeVisible()
  const box = (await more.boundingBox())!
  expect(box.width).toBeGreaterThanOrEqual(44)
  expect(box.height).toBeGreaterThanOrEqual(44)
  await more.tap()
  const sheet = page.getByRole('dialog', { name: 'Title actions' })
  await expect(sheet.getByRole('radio', { name: 'All tools' })).toBeChecked()
  await expect(sheet.getByRole('link', { name: 'Read', exact: true })).toBeVisible()
  const { scroll, client } = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth }))
  expect(scroll, 'page scrolls sideways').toBeLessThanOrEqual(client)
})
