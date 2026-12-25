import { expect, test, type Page } from '@playwright/test'

import { expectTargetsAtLeast44 } from './hitArea'
import { mockComic, SHOTS_DIR } from './comicMocks'
import { expectNoSidewaysScroll, json } from './mockHelpers'

// Phone project (390x844, touch): the comic viewer. Every /api call is mocked
// (comicMocks.ts); a catch-all aborts anything else and must stay unused.

const label = (page: Page) => page.getByTestId('comic-page-label')
const stage = (page: Page) => page.getByTestId('comic-stage')

// Visible controls in the viewer's bars are at least 44 px tall.
async function tallTargets(page: Page) {
  await expectTargetsAtLeast44(
    page.locator('.comic'),
    '.comic-head a, .comic-head button, .comic-bottom button, .comic-bottom input',
    { box: true },
  )
}

// Two touch points through the browser's own input pipeline (CDP), spreading apart.
async function pinchOut(page: Page, cx: number, cy: number) {
  const cdp = await page.context().newCDPSession(page)
  const pts = (d: number) => [{ x: cx - d, y: cy, id: 0 }, { x: cx + d, y: cy, id: 1 }]
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: pts(30) })
  for (const d of [45, 60, 80, 100]) await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: pts(d) })
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
  await cdp.detach()
}

// The settings sheet carries Page text and More, so the bars stay slim.
async function openPageText(page: Page) {
  await page.getByRole('button', { name: 'Settings', exact: true }).click()
  await page.getByRole('dialog', { name: 'Reader settings' }).getByRole('button', { name: 'Page text' }).click()
}
async function openMore(page: Page) {
  await page.getByRole('button', { name: 'Settings', exact: true }).click()
  await page.getByRole('dialog', { name: 'Reader settings' }).getByRole('button', { name: 'More', exact: true }).click()
}

test('phone: vertical manhwa is full width, no sideways scroll, 44 px bars, text in a sheet', async ({ page }) => {
  const s = await mockComic(page, { mediaType: 'manhwa', lastPage: 2 })
  await page.goto('/#/comic/7')
  await expect(page).toHaveURL(/page=2$/)
  await expect(label(page)).toHaveText('2 / 8')
  await expect(stage(page)).toHaveClass(/comic-stage-vertical/)
  const box = (await stage(page).boundingBox())!
  expect(Math.round(box.width)).toBe(390)
  expect(Math.round(box.x)).toBe(0)
  await expectNoSidewaysScroll(page)
  await tallTargets(page)

  // Pinch zoom: the page scales; a double tap goes back to fit.
  await pinchOut(page, 195, 500)
  await expect(page.getByTestId('comic-zoom-layer')).toHaveAttribute('style', /scale\((1\.[5-9]|[2-4])/)
  await expect(stage(page)).toHaveClass(/comic-zoomed/)
  await expectNoSidewaysScroll(page)
  await page.touchscreen.tap(195, 500)
  await page.touchscreen.tap(195, 500)
  await expect(stage(page)).not.toHaveClass(/comic-zoomed/)

  // Text: boxes are numbered on the page and the lines are in a bottom sheet.
  await openPageText(page)
  const sheet = page.getByRole('dialog', { name: 'Page 2 text' })
  await expect(sheet).toBeVisible()
  await expect(sheet.getByTestId('comic-lines').locator('li')).toHaveCount(3)
  await expect(sheet.getByTestId('comic-lines').locator('li').first()).toContainText('Where did you go last night? (p2)')
  await sheet.getByRole('button', { name: 'Close' }).click()
  await expect(page.getByTestId('comic-page').nth(1).locator('.comic-box')).toHaveCount(3)
  // On a phone the boxes carry numbers only.
  await expect(page.getByTestId('comic-page').nth(1).locator('.comic-box-line')).toHaveCount(0)
  await expectNoSidewaysScroll(page)

  expect(s.unmocked).toEqual([])
})

test('phone: manga pages right to left with tap thirds; the middle hides the bars', async ({ page }) => {
  const s = await mockComic(page, { id: 9, mediaType: 'manga', pageCount: 4, lastPage: 1 })
  await page.goto('/#/comic/9')
  await expect(page).toHaveURL(/page=1$/)
  await expect(label(page)).toHaveText('1 / 4')
  await expect(stage(page)).toHaveClass(/comic-stage-paged/)
  await expect(page.getByTestId('comic-page').locator('img')).toHaveJSProperty('complete', true)
  const box = (await stage(page).boundingBox())!
  const y = Math.min(box.y + box.height / 2, 600)
  await page.touchscreen.tap(box.x + box.width * 0.12, y)
  await expect(label(page)).toHaveText('2 / 4')
  await page.touchscreen.tap(box.x + box.width * 0.88, y)
  await expect(label(page)).toHaveText('1 / 4')
  await page.touchscreen.tap(box.x + box.width * 0.12, y)
  await expect(label(page)).toHaveText('2 / 4')
  await page.touchscreen.tap(box.x + box.width * 0.5, y)
  await expect(page.locator('.comic-bottom')).toBeHidden()
  await page.touchscreen.tap(box.x + box.width * 0.5, y)
  await expect(page.locator('.comic-bottom')).toBeVisible()
  await expectNoSidewaysScroll(page)
  await tallTargets(page)
  // Saved a second after the page settles (page 1 was already saved, so never re-sent).
  await expect.poll(() => s.progressPosts.at(-1), { timeout: 5000 }).toBe(2)
  expect(s.progressPosts).not.toContain(1)
  expect(s.unmocked).toEqual([])
})

test('phone: tapping text left as drawn shows its English instead of turning the page, and asks once', async ({ page }) => {
  // On the left edge, where a tap turns a right-to-left page. The page's only text, as on a credits page.
  const leftText = { x: 0, y: 300, w: 200, h: 500, source_text: '星星酒店' }
  await mockComic(page, { id: 9, mediaType: 'manga', pageCount: 4, lastPage: 1, noRegions: [0], leftText })
  const sent: unknown[] = []
  await page.route('**/api/translate', (route) => {
    sent.push(route.request().postDataJSON())
    return json(route, { translated_text: 'Star Hotel' })
  })
  await page.goto('/#/comic/9')
  await expect(label(page)).toHaveText('1 / 4')
  const mark = page.locator('[data-left-text]')
  await expect(mark).toHaveCount(1)
  const box = (await mark.boundingBox())!
  const sheet = page.getByRole('dialog', { name: 'Text left as drawn' })
  for (let i = 0; i < 2; i++) {
    await page.touchscreen.tap(box.x + box.width / 2, box.y + box.height / 2)
    await expect(sheet.getByText('Star Hotel')).toBeVisible()
    await expect(sheet.getByText('星星酒店')).toBeVisible()
    if (i === 0 && SHOTS_DIR) await page.screenshot({ path: `${SHOTS_DIR}/left-text-phone.png` })
    await sheet.getByRole('button', { name: 'Close' }).click()
    await expect(sheet).toHaveCount(0)
  }
  expect(sent).toEqual([{ text: '星星酒店', source_language: 'zh', target_language: 'en' }])
  await expect(label(page)).toHaveText('1 / 4')
  // Beside the text, the same edge still turns the page.
  await page.touchscreen.tap(box.x + box.width / 2, box.y + box.height + 40)
  await expect(label(page)).toHaveText('2 / 4')
})

test('phone: one page at a time at original size scrolls to both edges of a wide page', async ({ page }) => {
  const s = await mockComic(page, { id: 15, mediaType: 'manga', pageCount: 3, lastPage: 1, width: 800, height: 1200 })
  await page.goto('/#/comic/15')
  await expect(stage(page)).toHaveClass(/comic-stage-paged/)
  await page.getByRole('button', { name: 'Settings', exact: true }).click()
  const sheet = page.getByRole('dialog', { name: 'Reader settings' })
  await sheet.getByLabel('Fit', { exact: true }).selectOption('original')
  await sheet.getByRole('button', { name: 'Close' }).click()
  const fig = page.getByTestId('comic-page')
  await expect(fig).toHaveClass(/comic-fit-original/)
  await expect(fig.locator('img')).toHaveJSProperty('complete', true)
  const edges = (to: 'start' | 'end') =>
    fig.evaluate((f, end) => {
      f.scrollLeft = end ? f.scrollWidth : 0
      const img = f.querySelector('img')!.getBoundingClientRect()
      const box = f.getBoundingClientRect()
      return { scrollLeft: f.scrollLeft, figLeft: box.left, figRight: box.right, imgLeft: img.left, imgRight: img.right, imgWidth: img.width }
    }, to === 'end')
  const start = await edges('start')
  expect(start.imgWidth).toBe(800)
  expect(start.scrollLeft).toBe(0)
  // The page's left edge is reachable (not pushed off to the left by centring).
  expect(start.imgLeft).toBeGreaterThanOrEqual(start.figLeft - 0.5)
  const end = await edges('end')
  expect(end.imgRight).toBeLessThanOrEqual(end.figRight + 0.5)
  await expectNoSidewaysScroll(page)
  if (SHOTS_DIR) {
    await edges('start')
    await page.screenshot({ path: `${SHOTS_DIR}/phone-paged-original.png` })
  }
  expect(s.unmocked).toEqual([])
})

test('phone: a 403 image shows the permission message, no sideways scroll', async ({ page }) => {
  const s = await mockComic(page, { id: 12, imagesForbidden: true })
  await page.goto('/#/comic/12?page=1')
  await expect(page.getByTestId('comic-forbidden')).toHaveText('Needs media playback permission — ask the owner.')
  await expectNoSidewaysScroll(page)
  expect(s.unmocked).toEqual([])
})

test('screenshots: phone vertical, paged right to left and the text sheet', async ({ page }) => {
  test.skip(!SHOTS_DIR, 'set COMIC_SCREENS_DIR to save screenshots')
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme })
    const v = await mockComic(page, { id: 21, mediaType: 'manhwa', lastPage: 2, rendered: [1, 2] })
    await page.goto('/#/comic/21')
    await expect(page.getByTestId('comic-page').nth(1).locator('img')).toHaveJSProperty('complete', true)
    await page.evaluate(() => new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r()))))
    await page.screenshot({ path: `${SHOTS_DIR}/phone-vertical-${scheme}.png` })

    await page.unrouteAll({ behavior: 'ignoreErrors' })
    const p = await mockComic(page, { id: 22, mediaType: 'manga', pageCount: 6, lastPage: 1 })
    await page.goto('/#/comic/22?page=2')
    await expect(page.getByTestId('comic-page').locator('img')).toHaveJSProperty('complete', true)
    await stage(page).scrollIntoViewIfNeeded()
    await page.screenshot({ path: `${SHOTS_DIR}/phone-paged-rtl-${scheme}.png` })

    await openPageText(page)
    await expect(page.getByRole('dialog', { name: 'Page 2 text' }).locator('li')).toHaveCount(3)
    await page.screenshot({ path: `${SHOTS_DIR}/phone-text-${scheme}.png` })
    await page.evaluate(() => localStorage.clear())
    expect([...v.unmocked, ...p.unmocked]).toEqual([])
    await page.unrouteAll({ behavior: 'ignoreErrors' })
  }
})

test('phone: the top bar does not move when the pages finish loading', async ({ page }) => {
  await mockComic(page, { pagesDelayMs: 1500, pageCount: 12 })
  await page.goto('/#/comic/7')
  const translate = page.getByRole('button', { name: 'Translate', exact: true })
  await expect(label(page)).toHaveText('- / -')
  const before = await translate.boundingBox()
  await expect(label(page)).toHaveText('1 / 12')
  expect(await translate.boundingBox()).toEqual(before)
  await expectNoSidewaysScroll(page)
})

// The link is an inline 0.9em anchor, so its box is ~20px; what must be 44px is the area that still answers as it.
async function tapHeight(link: ReturnType<Page['locator']>) {
  return link.evaluate((el) => {
    el.scrollIntoView({ block: 'center' })
    const r = el.getBoundingClientRect()
    const x = r.left + r.width / 2
    const cy = r.top + r.height / 2
    const mine = (y: number) => {
      const at = document.elementFromPoint(x, y)
      return !!at && (el === at || el.contains(at))
    }
    let up = 0
    let down = 0
    while (up < 40 && mine(cy - up - 0.5)) up++
    while (down < 40 && mine(cy + down + 0.5)) down++
    return up + down
  })
}

test('phone: the original-page link in the More sheet has a 44 px tap area and no sideways scroll', async ({ page }) => {
  await mockComic(page, { id: 7, mediaType: 'manhua', sourceUrl: 'https://example.org/series/7' })
  await page.goto('/#/comic/7')
  await openMore(page)
  const link = page.getByRole('dialog', { name: 'More' }).getByRole('link', { name: 'Open original page' })
  await expect(link).toBeVisible()
  expect(await tapHeight(link)).toBeGreaterThanOrEqual(44)
  await expectNoSidewaysScroll(page)
})

test('phone: moving to another title drops the previous title\'s original-page link', async ({ page }) => {
  await mockComic(page, { id: 7, mediaType: 'manhua', sourceUrl: 'https://example.org/series/7' })
  await page.goto('/#/comic/7')
  await openMore(page)
  const link = page.getByRole('dialog', { name: 'More' }).getByRole('link', { name: 'Open original page' })
  await expect(link).toBeVisible()
  await page.keyboard.press('Escape')
  await page.keyboard.press('Escape')
  // Title 8 has no mocked detail, so its load fails; A's link must not linger.
  await page.evaluate(() => { window.location.hash = '#/comic/8' })
  await openMore(page)
  await expect(link).toHaveCount(0)
})

test('phone: a long vertical chapter keeps only the pages around the reader loaded', async ({ page }) => {
  const s = await mockComic(page, { mediaType: 'manhwa', pageCount: 150, lastPage: 75 })
  await page.goto('/#/comic/7')
  await expect(label(page)).toHaveText('75 / 150')
  await expect(page.getByTestId('comic-page')).toHaveCount(150)
  await expect(page.locator('[data-testid=comic-page] img')).toHaveCount(11)
  await expect(page.getByTestId('comic-page').nth(0).locator('img')).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})

test('phone: holding a translated page shows its original until release', async ({ page }) => {
  const s = await mockComic(page, { mediaType: 'manhwa', rendered: [0, 1, 2, 3, 4, 5, 6, 7] })
  await page.goto('/#/comic/7')
  const img = page.getByTestId('comic-page').first().locator('img')
  await expect(img).toHaveAttribute('src', /variant=rendered/)
  const box = (await img.boundingBox())!
  const at = { x: box.x + box.width / 2, y: box.y + 80 }
  const cdp = await page.context().newCDPSession(page)
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [at] })
  await expect(img).toHaveAttribute('src', /variant=original/)
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
  await expect(img).toHaveAttribute('src', /variant=rendered/)
  await cdp.detach()
  expect(s.images.some((i) => i.endsWith(':original'))).toBe(true)
})

test('phone: the bottom bar keeps each action on one line and a page badge shows the position', async ({ page }) => {
  await mockComic(page, { mediaType: 'manhwa', pageCount: 13, lastPage: 5 })
  await page.goto('/#/comic/7')
  const actions = page.locator('.comic-bottom .pbar-action')
  await expect(actions).toHaveCount(5)
  for (const a of await actions.all()) expect((await a.boundingBox())!.height).toBeLessThan(80)
  await expect(page.getByTestId('comic-page-badge')).toHaveText('5 / 13')
  await expectNoSidewaysScroll(page)
})
