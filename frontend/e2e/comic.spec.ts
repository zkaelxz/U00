import { expect, test, type Page } from '@playwright/test'

import { bannerPng, framedPng, mockComic, pageIdOf, SHOTS_DIR } from './comicMocks'
import { nextFrames } from './sourceHelpers'
import { ME } from './authMocks'
import { expectNoSidewaysScroll } from './mockHelpers'

// Comic viewer (#/comic/<id>) at the desktop viewport. Every /api call is
// mocked in comicMocks.ts; a catch-all aborts anything else, and each test
// ends by checking that nothing fell through to it.

const label = (page: Page) => page.getByTestId('comic-page-label')
const stage = (page: Page) => page.getByTestId('comic-stage')

// A desktop window is landscape and wide, so paged reading shows two pages unless a title opts out;
// tests about turning one page at a time opt out the way a reader would.
const singlePage = (page: Page, id: number) =>
  page.addInitScript((key) => localStorage.getItem(key) ?? localStorage.setItem(key, JSON.stringify({ spread: 'single' })), `baihe.pref.comic.view.${id}`)

test('manhua: resumes at the saved page in vertical scroll and saves progress', async ({ page }) => {
  const s = await mockComic(page, { mediaType: 'manhua', lastPage: 3 })
  await page.goto('/#/comic/7')
  await expect(page).toHaveURL(/#\/comic\/7\?page=3$/)
  await expect(page.getByRole('status')).toHaveText(/Resumed at page 3\./)
  await expect(label(page)).toHaveText('Page 3 of 8')
  await expect(stage(page)).toHaveClass(/comic-stage-vertical/)
  // Every page is laid out at its real size before it loads (no jump), lazily.
  const figs = page.getByTestId('comic-page')
  await expect(figs).toHaveCount(8)
  const img = figs.nth(2).locator('img')
  await expect(img).toHaveAttribute('width', '800')
  await expect(img).toHaveAttribute('height', '1200')
  await expect(figs.nth(7).locator('img')).toHaveAttribute('loading', 'lazy')
  expect(await img.evaluate((e) => getComputedStyle(e).imageOrientation)).toBe('none')
  await expect(page.getByTestId('comic-page').nth(2)).toBeInViewport()

  // Scrolling moves the current page; the hash follows without a history entry per page.
  await page.getByTestId('comic-page').nth(4).scrollIntoViewIfNeeded()
  await page.mouse.wheel(0, 200)
  await expect(label(page)).toHaveText(/Page [5-6] of 8/)
  const shown = Number((await label(page).textContent())!.match(/Page (\d)/)![1])
  await expect(page).toHaveURL(new RegExp(`page=${shown}$`))
  await expect.poll(() => s.progressPosts.at(-1), { timeout: 5000 }).toBe(shown)
  for (const c of s.calls.filter((c) => c.method === 'POST')) expect(c.body).toEqual({ page: expect.any(Number), at_ms: expect.any(Number), sent_at_ms: expect.any(Number) })
  // The next pages are fetched ahead of time.
  await expect.poll(() => s.images.includes(`${pageIdOf(7, shown + 1)}:original`)).toBe(true)

  // End jumps to the last page.
  await page.keyboard.press('End')
  await expect(label(page)).toHaveText('Page 8 of 8')
  await expect(page.getByTestId('comic-page').nth(7)).toBeInViewport()
  await expectNoSidewaysScroll(page)
  expect(s.unmocked).toEqual([])
})

test("with Text off each page's picture is described by its English, and a page without text says so", async ({ page }) => {
  const s = await mockComic(page, { mediaType: 'manhua', pageCount: 3, lastPage: 1, noRegions: [1] })
  await page.goto('/#/comic/7')
  const img = (n: number) => page.getByTestId('comic-page').nth(n).locator('img')
  await expect(img(0)).toHaveAttribute('alt', 'Page 1: Where did you go last night? (p1) Nowhere. I was reading. (p1) Then why is the lamp still warm? (p1)')
  await expect(img(1)).toHaveAttribute('alt', 'Page 2, no text')
  // The text boxes themselves stay hidden.
  await expect(page.getByTestId('comic-boxes')).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})

test('a long vertical chapter keeps only the pages around the reader loaded', async ({ page }) => {
  const s = await mockComic(page, { mediaType: 'manhua', pageCount: 150, lastPage: 75 })
  await page.goto('/#/comic/7')
  await expect(label(page)).toHaveText('Page 75 of 150')
  const figs = page.getByTestId('comic-page')
  // Every page keeps its sized box, so the strip's length and scroll position hold.
  await expect(figs).toHaveCount(150)
  await expect(page.locator('[data-testid=comic-page] img')).toHaveCount(11)
  await expect(figs.nth(74).locator('img')).toHaveCount(1)
  await expect(figs.nth(0).locator('img')).toHaveCount(0)
  await expect(figs.nth(149).locator('img')).toHaveCount(0)

  // Scrolling on releases the pages left behind and loads the ones reached.
  await page.keyboard.press('End')
  await expect(label(page)).toHaveText('Page 150 of 150')
  await expect(figs.nth(149).locator('img')).toHaveCount(1)
  await expect(figs.nth(74).locator('img')).toHaveCount(0)
  expect(await page.locator('[data-testid=comic-page] img').count()).toBeLessThanOrEqual(12)
  expect(s.unmocked).toEqual([])
})

// A scroll callback that lands after the user left (the router re-renders a
// moment after hashchange) must not rewrite the hash back to the comic.
test('leaving the comic mid-scroll stays on the library', async ({ page }) => {
  await mockComic(page, { mediaType: 'manhua', lastPage: 1 })
  await page.addInitScript(() => {
    const w = window as unknown as { __io: IntersectionObserverCallback[] }
    const Orig = window.IntersectionObserver
    w.__io = []
    window.IntersectionObserver = class extends Orig {
      constructor(cb: IntersectionObserverCallback, o?: IntersectionObserverInit) {
        super(cb, o)
        w.__io.push(cb)
      }
    } as typeof IntersectionObserver
  })
  await page.goto('/#/comic/7?page=1')
  await expect(label(page)).toHaveText('Page 1 of 8')
  await page.evaluate(() => {
    const w = window as unknown as { __io: IntersectionObserverCallback[] }
    window.location.hash = '#/library'
    const target = document.querySelector('[data-page="4"]')!
    w.__io[w.__io.length - 1]([{ isIntersecting: true, target } as unknown as IntersectionObserverEntry], null as never)
  })
  await expect(page).toHaveURL('/#/library')
  // A late redirect back would be a state change after the fake intersection; two frames let it commit.
  await nextFrames(page)
  await expect(page).toHaveURL('/#/library')
})

test('manga: one page at a time, right to left, keys, taps and the scrubber', async ({ page }) => {
  await singlePage(page, 9)
  const s = await mockComic(page, { id: 9, mediaType: 'manga', pageCount: 5, lastPage: 1 })
  await page.goto('/#/comic/9?page=1')
  await expect(label(page)).toHaveText('Page 1 of 5')
  await expect(stage(page)).toHaveClass(/comic-stage-paged/)
  await expect(page.getByTestId('comic-page')).toHaveCount(1)
  await expect(page.getByRole('status')).toHaveCount(0)
  await expect(page.getByLabel('Page', { exact: true })).toHaveAttribute('dir', 'rtl')

  // Right to left: ArrowLeft goes forward, ArrowRight back.
  await page.keyboard.press('ArrowLeft')
  await expect(label(page)).toHaveText('Page 2 of 5')
  await expect(page).toHaveURL(/page=2$/)
  await page.keyboard.press('ArrowRight')
  await expect(label(page)).toHaveText('Page 1 of 5')
  await page.keyboard.press('Space')
  await expect(label(page)).toHaveText('Page 2 of 5')

  // Paged mode preloads the next page and the one before it.
  await expect.poll(() => s.images.includes(`${pageIdOf(9, 2)}:original`)).toBe(true)
  await expect.poll(() => s.images.includes(`${pageIdOf(9, 0)}:original`)).toBe(true)

  // The left third of the page goes forward; the middle hides the bars.
  const box = (await stage(page).boundingBox())!
  await page.mouse.click(box.x + box.width * 0.1, box.y + box.height / 2)
  await expect(label(page)).toHaveText('Page 3 of 5')
  await page.mouse.click(box.x + box.width * 0.9, box.y + box.height / 2)
  await expect(label(page)).toHaveText('Page 2 of 5')
  await page.mouse.click(box.x + box.width * 0.5, box.y + box.height / 2)
  await expect(label(page)).toBeHidden()
  await page.mouse.click(box.x + box.width * 0.5, box.y + box.height / 2)
  await expect(label(page)).toBeVisible()

  // Mirrored pager: "Next page" sits on the left.
  const next = await page.getByRole('button', { name: 'Next page' }).boundingBox()
  const prev = await page.getByRole('button', { name: 'Previous page' }).boundingBox()
  expect(next!.x).toBeLessThan(prev!.x)
  await page.getByLabel('Page', { exact: true }).fill('5')
  await expect(label(page)).toHaveText('Page 5 of 5')
  await expect(page.getByRole('button', { name: 'Next page' })).toBeDisabled()
  await page.keyboard.press('Home')
  await expect(label(page)).toHaveText('Page 1 of 5')

  // Zoom from the bar; a page turn keeps it.
  await page.getByRole('button', { name: 'Zoom in' }).click()
  await expect(page.getByRole('button', { name: 'Reset zoom' })).toHaveText('125%')
  await expect(page.getByTestId('comic-zoom-layer')).toHaveAttribute('style', /scale\(1\.25\)/)
  await page.keyboard.press('ArrowLeft')
  await expect(label(page)).toHaveText('Page 2 of 5')
  await expect(page.getByRole('button', { name: 'Reset zoom' })).toHaveText('125%')
  await expect(page.getByTestId('comic-zoom-layer')).toHaveAttribute('style', /scale\(1\.25\)/)

  // The view choice is remembered for this drama.
  await page.getByRole('button', { name: 'View settings' }).click()
  await page.getByLabel('Reading mode', { exact: true }).selectOption('vertical')
  await expect(stage(page)).toHaveClass(/comic-stage-vertical/)
  await expect(label(page)).toHaveText('Page 2 of 5')
  const stored = await page.evaluate(() => localStorage.getItem('baihe.pref.comic.view.9'))
  expect(JSON.parse(stored!)).toMatchObject({ mode: 'vertical', rtl: true })
  await page.reload()
  await expect(stage(page)).toHaveClass(/comic-stage-vertical/)
  expect(s.unmocked).toEqual([])
})

test('reader settings: tap zones, background and the page number are kept on this device', async ({ page }) => {
  await singlePage(page, 9)
  const s = await mockComic(page, { id: 9, mediaType: 'manga', pageCount: 5, lastPage: 3 })
  // A white margin around the picture, so there is something to trim.
  await page.route(/\/api\/scanlate\/dramas\/9\/pages\/\d+\/image/, (route) => route.fulfill({ status: 200, contentType: 'image/png', body: framedPng(400, 600, 40) }))
  await page.goto('/#/comic/9?page=3')
  await expect(label(page)).toHaveText('Page 3 of 5')
  await page.getByRole('button', { name: 'View settings' }).click()
  await page.getByLabel('Tap zones', { exact: true }).selectOption('sides')
  await page.getByLabel('Background', { exact: true }).selectOption('black')
  await page.getByRole('checkbox', { name: 'Show page number' }).uncheck()
  await expect(page.locator('.comic')).toHaveClass(/comic-bg-black/)
  await page.getByLabel('Colour filter', { exact: true }).selectOption('grayscale')
  await page.getByLabel('Brightness', { exact: true }).fill('60')
  await expect(stage(page)).toHaveCSS('filter', /brightness\(0\.6\) grayscale\(1\)/)
  // Crop borders: the picture slides under a trimmed frame once its flat margin is measured.
  await page.getByRole('checkbox', { name: 'Crop borders' }).check()
  await expect(stage(page).locator('img').first()).toHaveCSS('position', 'absolute')
  await page.keyboard.press('Escape')
  // Left / right: a tap in the middle-left still turns the page (right to left, so left goes forward).
  const box = (await stage(page).boundingBox())!
  await page.mouse.click(box.x + box.width * 0.4, box.y + box.height / 2)
  await expect(label(page)).toHaveText('Page 4 of 5')
  await expect(page.getByTestId('comic-page-badge')).toHaveCount(0)
  // Off: taps only show or hide the bars.
  await page.getByRole('button', { name: 'View settings' }).click()
  await page.getByLabel('Tap zones', { exact: true }).selectOption('off')
  await page.keyboard.press('Escape')
  await page.mouse.click(box.x + box.width * 0.1, box.y + box.height / 2)
  await expect(label(page)).toBeHidden()
  await page.mouse.click(box.x + box.width * 0.1, box.y + box.height / 2)
  await expect(label(page)).toHaveText('Page 4 of 5')
  // The keyboard gets hidden bars back too.
  for (const key of ['Escape', 'Tab']) {
    await page.mouse.click(box.x + box.width * 0.1, box.y + box.height / 2)
    await expect(label(page)).toBeHidden()
    await page.keyboard.press(key)
    await expect(label(page)).toBeVisible()
  }
  await page.reload()
  await expect(page.locator('.comic')).toHaveClass(/comic-bg-black/)
  await expect(stage(page)).toHaveCSS('filter', /grayscale\(1\)/)
  expect(s.unmocked).toEqual([])
})

test('Trim ad strips is offered for Japanese titles only', async ({ page }) => {
  await mockComic(page, { mediaType: 'manga', language: 'ja', pageCount: 3, lastPage: 1 })
  await page.goto('/#/comic/7')
  await page.getByRole('button', { name: 'View settings' }).click()
  await expect(page.getByRole('checkbox', { name: 'Trim ad strips' })).toBeVisible()
})

test('Trim ad strips: a header that repeats on the pages is trimmed', async ({ page }) => {
  await mockComic(page, { mediaType: 'manga', language: 'ja', pageCount: 6, lastPage: 1, noRegions: [0, 1, 2, 3, 4, 5], width: 200, height: 300 })
  await page.route(/\/api\/scanlate\/dramas\/7\/pages\/(\d+)\/image/, (route) => {
    const id = Number(/pages\/(\d+)\/image/.exec(route.request().url())![1])
    return route.fulfill({ status: 200, contentType: 'image/png', body: bannerPng(id, 200, 300, 28) })
  })
  await page.goto('/#/comic/7')
  const img = stage(page).locator('img').first()
  await expect(img).not.toHaveCSS('position', 'absolute')
  await page.getByRole('button', { name: 'View settings' }).click()
  await page.getByRole('checkbox', { name: 'Trim ad strips' }).check()
  await expect(img).toHaveCSS('position', 'absolute')
})

test('Trim ad strips is not offered for a Chinese title', async ({ page }) => {
  await mockComic(page, { mediaType: 'manhua', language: 'zh', pageCount: 3, lastPage: 1 })
  await page.goto('/#/comic/7')
  await page.getByRole('button', { name: 'View settings' }).click()
  await expect(page.getByRole('checkbox', { name: 'Crop borders' })).toBeVisible()
  await expect(page.getByRole('checkbox', { name: 'Trim ad strips' })).toHaveCount(0)
})

test('panel by panel: each key zooms to the next panel, then turns the page; back reads it backwards', async ({ page }) => {
  const s = await mockComic(page, { id: 9, mediaType: 'manga', pageCount: 4, lastPage: 1 })
  await page.goto('/#/comic/9?page=2')
  // A wide desktop window shows two pages under Automatic (the cover stands alone); the switch reads one at a time.
  await expect(page.getByTestId('comic-page')).toHaveCount(2)
  const layer = page.getByTestId('comic-zoom-layer')
  await page.getByRole('button', { name: 'View settings' }).click()
  await page.getByRole('switch', { name: 'Panel by panel' }).click()
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('comic-page')).toHaveCount(1)
  await expect(label(page)).toHaveText('Page 2 of 4')
  await expect(layer).toHaveAttribute('style', /scale/)
  const first = await layer.getAttribute('style')

  // A narrower window keeps the panel zoomed, fitted again.
  await page.setViewportSize({ width: 1000, height: 700 })
  await expect.poll(() => layer.getAttribute('style')).not.toBe(first)
  await expect(layer).toHaveAttribute('style', /scale/)
  await page.setViewportSize({ width: 1280, height: 720 })
  await expect(layer).toHaveAttribute('style', first!)
  // Another fit lays the page out again and the panel is fitted again, not dropped (a tall window, so the
  // panel still fits on screen at full width).
  await page.setViewportSize({ width: 1280, height: 2400 })
  await page.getByRole('button', { name: 'View settings' }).click()
  await page.getByLabel('Fit', { exact: true }).selectOption('width')
  await page.keyboard.press('Escape')
  await expect.poll(() => layer.getAttribute('style')).not.toBe(first)
  await expect(layer).toHaveAttribute('style', /scale/)
  await page.getByRole('button', { name: 'View settings' }).click()
  await page.getByLabel('Fit', { exact: true }).selectOption('height')
  await page.keyboard.press('Escape')
  await page.setViewportSize({ width: 1280, height: 720 })
  await expect(layer).toHaveAttribute('style', first!)

  await page.keyboard.press('ArrowLeft')
  await expect(label(page)).toHaveText('Page 2 of 4')
  await expect.poll(() => layer.getAttribute('style')).not.toBe(first)
  const second = await layer.getAttribute('style')
  await page.keyboard.press('ArrowLeft')
  await expect(label(page)).toHaveText('Page 3 of 4')
  await expect(layer).toHaveAttribute('style', first!)

  // Back from the first panel opens the page before on its last panel.
  await page.keyboard.press('ArrowRight')
  await expect(label(page)).toHaveText('Page 2 of 4')
  await expect(layer).toHaveAttribute('style', second!)

  // A page without panels shows whole.
  await page.keyboard.press('End')
  await expect(label(page)).toHaveText('Page 4 of 4')
  await expect(layer).not.toHaveAttribute('style', /scale/)
  expect(JSON.parse((await page.evaluate(() => localStorage.getItem('baihe.pref.comic.panels')))!)).toBe(true)
  expect(s.unmocked).toEqual([])
})

test('panel by panel in Fit width: a panel taller than the window is scrolled to instead of zoomed', async ({ page }) => {
  // A tall page (not tall enough to count as a strip): at full width, each half-page panel is taller than the window.
  const s = await mockComic(page, { id: 9, mediaType: 'manga', pageCount: 4, lastPage: 1, width: 800, height: 1500 })
  await page.setViewportSize({ width: 1280, height: 720 })
  await page.goto('/#/comic/9?page=2')
  await page.getByRole('button', { name: 'View settings' }).click()
  await page.getByRole('switch', { name: 'Panel by panel' }).click()
  await page.getByLabel('Fit', { exact: true }).selectOption('width')
  await page.keyboard.press('Escape')
  const layer = page.getByTestId('comic-zoom-layer')
  const img = page.getByTestId('comic-page').locator('img')
  // Where a panel's top is on screen: the mocked panels start 3% and 52% down the page.
  const panelTop = async (y: number) => {
    const box = (await img.boundingBox())!
    return box.y + y * box.height
  }
  await expect(layer).not.toHaveAttribute('style', /scale/)
  await expect.poll(async () => Math.round(await panelTop(0.03))).toBeLessThan(200)
  const before = await page.evaluate(() => window.scrollY)
  await page.keyboard.press('ArrowLeft')
  await expect(label(page)).toHaveText('Page 2 of 4')
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(before + 300)
  const second = await panelTop(0.52)
  expect(second).toBeGreaterThanOrEqual(0)
  expect(second).toBeLessThan(200)
  await expect(layer).not.toHaveAttribute('style', /scale/)
  expect(s.unmocked).toEqual([])
})

test('Typeset and Text: rendered pages, boxes and the side panel, text only', async ({ page }) => {
  await singlePage(page, 11)
  const s = await mockComic(page, { id: 11, mediaType: 'manga', pageCount: 3, rendered: [0], firstPageText: '<b>Bold?</b> & more' })
  await page.goto('/#/comic/11?page=1')
  const img = page.getByTestId('comic-page').locator('img')
  await expect(img).toHaveAttribute('src', /variant=rendered&size=reader&v=1700000000$/)
  const typeset = page.getByRole('button', { name: 'Typeset' })
  await expect(typeset).toHaveAttribute('aria-pressed', 'true')
  await typeset.click()
  await expect(img).toHaveAttribute('src', /variant=original/)
  await typeset.click()

  await page.getByRole('button', { name: 'Text' }).click()
  const boxes = page.getByTestId('comic-boxes').locator('.comic-box')
  await expect(boxes).toHaveCount(3)
  // Box 1 (idx 0) sits at 55% / 6% of the page.
  const style = await boxes.first().getAttribute('style')
  expect(style).toContain('left: 55%')
  expect(style).toContain('top: 6%')
  const panel = page.getByRole('complementary', { name: 'Page text' })
  const lines = panel.getByTestId('comic-lines').locator('li')
  await expect(lines).toHaveCount(3)
  // Server text is shown literally, never as markup.
  await expect(lines.first()).toContainText('<b>Bold?</b> & more')
  await expect(page.locator('.comic b')).toHaveCount(0)
  await expect(lines.nth(1)).toContainText('Nowhere. I was reading. (p1)')
  await expect(lines.nth(1)).toContainText('哪儿也没去，我在看书。')

  // Page 2 has no typeset image: it falls back to the original.
  await page.keyboard.press('ArrowLeft')
  await expect(img).toHaveAttribute('src', /pages\/1102\/image\?variant=original/)
  await expect(panel.getByRole('heading')).toHaveText('Page 2 text')
  await expect(lines.first()).toContainText('(p2)')
  expect(s.calls.filter((c) => c.path.endsWith('/regions')).length).toBe(2)
  expect(s.unmocked).toEqual([])
})

test('a failed text read is asked for again with Try again', async ({ page }) => {
  const s = await mockComic(page, { id: 12, mediaType: 'manga', pageCount: 3, regionsFailFirst: true })
  await page.goto('/#/comic/12?page=1')
  await page.getByRole('button', { name: 'Text' }).click()
  const panel = page.getByRole('complementary', { name: 'Page text' })
  await expect(panel.getByRole('alert')).toContainText('Could not load the text for this page.')
  await panel.getByRole('button', { name: 'Try again' }).click()
  await expect(panel.getByTestId('comic-lines').locator('li')).toHaveCount(3)
  expect(s.calls.filter((c) => c.path.endsWith('/regions')).length).toBe(2)
  expect(s.unmocked).toEqual([])
})

test('leaving within a second of turning a page still saves it', async ({ page }) => {
  await singlePage(page, 13)
  const s = await mockComic(page, { id: 13, mediaType: 'manga', pageCount: 5, lastPage: 1 })
  await page.goto('/#/comic/13?page=1')
  await expect(label(page)).toHaveText('Page 1 of 5')
  await page.getByRole('button', { name: 'Next page' }).click()
  await expect(label(page)).toHaveText('Page 2 of 5')
  // Gone before the one-second wait is over.
  await page.goto('/#/library')
  await expect.poll(() => s.progressPosts, { timeout: 5000 }).toEqual([2])
})

test('a failed saved-page read never overwrites it; moving still saves', async ({ page }) => {
  // One page at a time: sitting on page 1 sends nothing, turning to page 2 saves 2.
  // The save is debounced by a timer; a fake clock lets the test run it out without waiting.
  await page.clock.install()
  await singlePage(page, 14)
  const s = await mockComic(page, { id: 14, mediaType: 'manga', pageCount: 5, lastPage: 4, progressFails: true })
  await page.goto('/#/comic/14')
  await expect(page).toHaveURL(/#\/comic\/14\?page=1$/)
  await expect(page.getByTestId('comic-page').locator('img')).toHaveJSProperty('complete', true)
  // Proving a non-event: no progress save may follow arrival, so run the debounce timer out first.
  await page.clock.runFor(2500)
  expect(s.calls.filter((c) => c.method === 'GET' && c.path.endsWith('/progress')).length).toBe(1)
  expect(s.progressPosts).toEqual([])
  await page.getByRole('button', { name: 'Next page' }).click()
  await expect(label(page)).toHaveText('Page 2 of 5')
  await expect.poll(() => s.progressPosts, { timeout: 5000 }).toEqual([2])
  expect(s.unmocked).toEqual([])

  // Vertical scroll: page 1 in view on arrival is not a move either.
  await page.unrouteAll({ behavior: 'ignoreErrors' })
  const v = await mockComic(page, { id: 16, mediaType: 'manhua', pageCount: 6, lastPage: 4, progressFails: true })
  await page.goto('/#/comic/16')
  await expect(page).toHaveURL(/#\/comic\/16\?page=1$/)
  await expect(page.getByTestId('comic-page').first().locator('img')).toHaveJSProperty('complete', true)
  // Proving a non-event: same as above for the vertical reader.
  await page.clock.runFor(2500)
  expect(v.progressPosts).toEqual([])
  await page.keyboard.press('End')
  await expect(label(page)).toHaveText('Page 6 of 6')
  await expect.poll(() => v.progressPosts.at(-1), { timeout: 5000 }).toBe(6)
  expect(v.progressPosts).not.toContain(1)
  expect(v.unmocked).toEqual([])
})

test('an old tab whose address names a page saves nothing until a page is turned', async ({ page }) => {
  // The save is debounced by a timer; a fake clock lets the test run it out without waiting.
  await page.clock.install()
  await singlePage(page, 17)
  const s = await mockComic(page, { id: 17, mediaType: 'manga', pageCount: 6, lastPage: 5 })
  await page.goto('/#/comic/17?page=2')
  await expect(label(page)).toHaveText('Page 2 of 6')
  await expect(page.getByTestId('comic-page').locator('img')).toHaveJSProperty('complete', true)
  // Proving a non-event: the place saved since (page 5) must stay the newest.
  await page.clock.runFor(2500)
  expect(s.progressPosts).toEqual([])
  await page.getByRole('button', { name: 'Next page' }).click()
  await expect(label(page)).toHaveText('Page 3 of 6')
  await expect.poll(() => s.progressPosts, { timeout: 5000 }).toEqual([3])
  expect(s.unmocked).toEqual([])
})

test('a page turned just before the device sleeps is saved with the time it was shown', async ({ page }) => {
  await page.clock.install()
  await singlePage(page, 19)
  const s = await mockComic(page, { id: 19, mediaType: 'manga', pageCount: 6, lastPage: 2 })
  await page.goto('/#/comic/19')
  await expect(label(page)).toHaveText('Page 2 of 6')
  await page.clock.pauseAt(new Date(Date.now() + 60_000))
  await page.getByRole('button', { name: 'Next page' }).click()
  await expect(label(page)).toHaveText('Page 3 of 6')
  const shown = await page.evaluate(() => Date.now())
  // As a closed lid: eight hours pass and the waiting save runs on waking.
  await page.clock.fastForward('08:00:00')
  await expect.poll(() => s.progressPosts, { timeout: 5000 }).toEqual([3])
  const body = s.calls.find((c) => c.method === 'POST' && c.path.endsWith('/progress'))!.body as { at_ms: number; sent_at_ms: number }
  expect(body.at_ms).toBe(shown)
  expect(body.sent_at_ms - body.at_ms).toBeGreaterThanOrEqual(8 * 3600_000)
})

test('a page the layout alone moved to is not a reading place, one scrolled to is', async ({ page }) => {
  await page.clock.install()
  // Short pages: with page 3 put at the top, page 4 is the one across the middle of the window.
  const s = await mockComic(page, { id: 18, mediaType: 'manhua', pageCount: 12, width: 800, height: 120, lastPage: 11 })
  await page.goto('/#/comic/18?page=3')
  await expect(label(page)).toHaveText('Page 4 of 12')
  await page.clock.runFor(2500)
  expect(s.progressPosts).toEqual([])
  await page.mouse.move(600, 400)
  await page.mouse.wheel(0, 400)
  await expect(label(page)).toHaveText(/Page [6-8] of 12/)
  await expect.poll(async () => `Page ${s.progressPosts.at(-1)} of 12` === (await label(page).textContent()), { timeout: 5000 }).toBe(true)
  expect(s.unmocked).toEqual([])
})

test('a 403 image says media playback permission is needed', async ({ page }) => {
  const s = await mockComic(page, { id: 12, imagesForbidden: true, lastPage: null })
  await page.goto('/#/comic/12')
  // No saved progress allowed: starts at page 1.
  await expect(page).toHaveURL(/#\/comic\/12\?page=1$/)
  await expect(page.getByTestId('comic-forbidden')).toHaveText('Needs media playback permission — ask the owner.')
  await expect(page.getByTestId('comic-page').first()).toContainText('Needs media playback permission — ask the owner.')
  await expect(page.getByTestId('comic-page').first().locator('img')).toHaveCount(0)
  expect(s.calls.some((c) => c.method === 'HEAD')).toBe(true)
  expect(s.unmocked).toEqual([])
})

test('the Reader sends a comic with no lines to the comic viewer', async ({ page }) => {
  const s = await mockComic(page, { id: 13, mediaType: 'manhwa', lastPage: 2 })
  const json = (body: unknown) => (route: import('@playwright/test').Route) => route.fulfill({ json: body })
  await page.route(/\/api\/reader\/dramas\/13\/overview$/, json({ line_count: 0, last_page: 1, last_line_idx: null, percent_complete: 0, word_count: 0, char_count: 0 }))
  await page.route(/\/api\/reader\/dramas\/13\/(media|vocab)$/, (route) => route.fulfill({ status: 404, json: { error: { code: 'not_found', message: 'x' } } }))
  await page.route(/\/api\/listen\/dramas\/13\/config$/, (route) => route.fulfill({ status: 404, json: { error: { code: 'not_found', message: 'x' } } }))
  await page.route(/\/api\/glossary\/dramas\/13\/terms$/, json([]))
  await page.route(/\/api\/translate\/engines$/, json({ items: [] }))
  await page.goto('/#/read/13')
  await expect(page).toHaveURL(/#\/comic\/13\?page=2$/)
  await expect(label(page)).toHaveText('Page 2 of 8')
  await expect(page.getByTestId('rail-title')).toHaveAttribute('href', '#/drama/13')
  await expect(page.getByTestId('rail-title')).toHaveAttribute('aria-current', 'page')
  await expect(page.getByRole('link', { name: 'Library' }).first()).not.toHaveAttribute('aria-current', 'page')
  expect(s.unmocked).toEqual([])
})

test('screenshots: desktop vertical, paged right to left and the text panel', async ({ page }) => {
  test.skip(!SHOTS_DIR, 'set COMIC_SCREENS_DIR to save screenshots')
  await page.setViewportSize({ width: 1440, height: 900 })
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme })
    const v = await mockComic(page, { id: 21, mediaType: 'manhwa', lastPage: 2, rendered: [1, 2] })
    await page.goto('/#/comic/21')
    await expect(page.getByTestId('comic-page').nth(1).locator('img')).toHaveJSProperty('complete', true)
    await page.evaluate(() => new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r()))))
    await page.screenshot({ path: `${SHOTS_DIR}/desktop-vertical-${scheme}.png` })

    await page.unrouteAll({ behavior: 'ignoreErrors' })
    const p = await mockComic(page, { id: 22, mediaType: 'manga', pageCount: 6, lastPage: 1 })
    await page.goto('/#/comic/22?page=2')
    await expect(page.getByTestId('comic-page').locator('img')).toHaveJSProperty('complete', true)
    await page.screenshot({ path: `${SHOTS_DIR}/desktop-paged-rtl-${scheme}.png` })

    await page.getByRole('button', { name: 'Text' }).click()
    await expect(page.getByTestId('comic-lines').locator('li')).toHaveCount(3)
    await page.screenshot({ path: `${SHOTS_DIR}/desktop-text-${scheme}.png` })
    await page.evaluate(() => localStorage.clear())
    expect([...v.unmocked, ...p.unmocked]).toEqual([])
    await page.unrouteAll({ behavior: 'ignoreErrors' })
  }
})

test('the top bar does not move when the pages finish loading', async ({ page }) => {
  await mockComic(page, { pagesDelayMs: 1500 })
  await page.goto('/#/comic/7')
  const translate = page.getByRole('button', { name: 'Translate', exact: true })
  await expect(label(page)).toHaveText('Page - of -')
  await expect(page.getByRole('navigation', { name: 'Pages' }).getByRole('button', { name: 'Next page' })).toBeDisabled()
  const before = await translate.boundingBox()
  await expect(label(page)).toHaveText('Page 1 of 8')
  const after = await translate.boundingBox()
  expect(before).not.toBeNull()
  expect(after).toEqual(before)
  await expectNoSidewaysScroll(page)
})

test('on the PC, "Open original page" opens the link as imported, query kept', async ({ page, context }) => {
  const s = await mockComic(page, { sourceUrl: 'https://example.org/watch' })
  const full = 'https://example.org/watch?v=abc123&list=PL1'
  await page.route(/\/api\/dramas\/7\/source-link$/, (route) => route.fulfill({ json: { url: full } }))
  await context.route('https://example.org/**', (route) => route.fulfill({ contentType: 'text/html', body: '<p>original</p>' }))
  await page.goto('/#/comic/7')
  const link = page.locator('.comic-head').getByRole('link', { name: 'Open original page' })
  // The page holds only the cleaned link; the full one is fetched on the click.
  await expect(link).toHaveAttribute('href', 'https://example.org/watch')
  const popup = page.waitForEvent('popup')
  await link.click()
  await (await popup).waitForURL(full)
  expect(s.unmocked).toEqual([])
})

test('off the PC, "Open original page" opens the cleaned link and never asks for the full one', async ({ page, context }) => {
  const s = await mockComic(page, { sourceUrl: 'https://example.org/watch' })
  const asked: string[] = []
  page.on('request', (r) => { if (r.url().includes('source-link')) asked.push(r.url()) })
  await page.route(/\/api\/meta$/, (route) =>
    route.fulfill({ json: { app: 'Baihe Studio', api_version: '0.1', environment: 'test', local: false } }))
  await context.route('https://example.org/**', (route) => route.fulfill({ contentType: 'text/html', body: '<p>original</p>' }))
  await page.goto('/#/comic/7')
  const popup = page.waitForEvent('popup')
  await page.locator('.comic-head').getByRole('link', { name: 'Open original page' }).click()
  await (await popup).waitForURL('https://example.org/watch')
  expect(asked).toEqual([])
  expect(s.unmocked.filter((u) => !u.includes('/api/diagnostics/remote-health'))).toEqual([])
})

test('on the PC, a refused source-link request still opens the cleaned link', async ({ page, context }) => {
  const s = await mockComic(page, { sourceUrl: 'https://example.org/watch' })
  await page.route(/\/api\/dramas\/7\/source-link$/, (route) =>
    route.fulfill({ status: 403, json: { error: { code: 'forbidden', message: 'Not allowed.' } } }))
  await context.route('https://example.org/**', (route) => route.fulfill({ contentType: 'text/html', body: '<p>original</p>' }))
  await page.goto('/#/comic/7')
  const popup = page.waitForEvent('popup')
  await page.locator('.comic-head').getByRole('link', { name: 'Open original page' }).click()
  await (await popup).waitForURL('https://example.org/watch')
  expect(s.unmocked).toEqual([])
})

test('manga: two pages side by side in landscape, right page first, wide and first pages alone', async ({ page }) => {
  const s = await mockComic(page, { id: 31, mediaType: 'manga', pageCount: 6, lastPage: 1 })
  await page.goto('/#/comic/31?page=1')
  const figs = page.getByTestId('comic-page')
  // The first page stands alone like a cover.
  await expect(figs).toHaveCount(1)
  await expect(label(page)).toHaveText('Page 1 of 6')

  await page.keyboard.press('ArrowLeft')
  await expect(figs).toHaveCount(2)
  await expect(stage(page)).toHaveClass(/comic-stage-spread/)
  await expect(label(page)).toHaveText('Pages 2–3 of 6')
  // Right to left: the lower page number is on the right.
  const nums = await figs.evaluateAll((els) => els.map((e) => ({ n: e.getAttribute('data-page'), x: e.getBoundingClientRect().x })))
  expect(nums.map((f) => f.n)).toEqual(['3', '2'])
  expect(nums[0].x).toBeLessThan(nums[1].x)
  await expect.poll(() => s.progressPosts.at(-1), { timeout: 5000 }).toBe(2)

  // A whole spread per step; both numbers are in the top bar's page counter too.
  await page.keyboard.press('ArrowLeft')
  await expect(label(page)).toHaveText('Pages 4–5 of 6')
  await page.keyboard.press('ArrowLeft')
  await expect(figs).toHaveCount(1)
  await expect(label(page)).toHaveText('Page 6 of 6')

  // Choosing one page at a time is kept.
  await page.getByRole('button', { name: 'View settings' }).click()
  await page.getByLabel('Double page', { exact: true }).selectOption('single')
  await expect(figs).toHaveCount(1)
  expect(JSON.parse((await page.evaluate(() => localStorage.getItem('baihe.pref.comic.view.31')))!)).toMatchObject({ spread: 'single' })
  expect(s.unmocked).toEqual([])
})

test('a type default from Settings > Reading decides how a new manhua opens', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('baihe.pref.comic.typeReading.manhua', JSON.stringify('rtl')))
  const s = await mockComic(page, { mediaType: 'manhua' })
  await page.goto('/#/comic/7')
  await expect(stage(page)).not.toHaveClass(/comic-stage-vertical/)
  expect(s.unmocked).toEqual([])
})

test('a signed-in account\'s saved reader look is adopted on this device, and a change is saved back to it', async ({ page }) => {
  const s = await mockComic(page, { mediaType: 'manhua' })
  const saved = { tap_zones: 'sides', background: 'black', page_number: false, keep_awake: true, brightness: 70, colour: 'none', invert_taps: false, crop_borders: true, trim_ads: false }
  await page.route('**/api/auth/me', (r) => r.fulfill({ json: { ...ME.signedIn, preferences: { reader_look: saved } } }))
  const puts: unknown[] = []
  await page.route('**/api/auth/preferences', (r) => {
    puts.push(r.request().postDataJSON())
    return r.fulfill({ json: {} })
  })
  await page.goto('/#/comic/7')
  await expect(label(page)).toBeVisible()
  await expect.poll(() => page.evaluate(() => localStorage.getItem('baihe.pref.comic.look'))).toContain('"brightness":70')
  await page.getByRole('button', { name: 'View settings' }).click()
  await page.getByRole('checkbox', { name: 'Show page number' }).check()
  await expect.poll(() => puts.length).toBeGreaterThan(0)
  expect(puts[0]).toMatchObject({ reader_look: { brightness: 70, page_number: true, background: 'black' } })
  expect(s.unmocked).toEqual([])
})

test('an account with no saved reader look takes this browser\'s look when it signs in', async ({ page }) => {
  const s = await mockComic(page, { mediaType: 'manhua' })
  await page.addInitScript(() => localStorage.setItem('baihe.pref.comic.look', JSON.stringify({ brightness: 60, pageNumber: false })))
  await page.route('**/api/auth/me', (r) => r.fulfill({ json: ME.signedIn }))
  const puts: unknown[] = []
  await page.route('**/api/auth/preferences', (r) => {
    puts.push(r.request().postDataJSON())
    return r.fulfill({ json: {} })
  })
  await page.goto('/#/comic/7')
  await expect(label(page)).toBeVisible()
  await expect.poll(() => puts.length).toBeGreaterThan(0)
  expect(puts[0]).toMatchObject({ reader_look: { brightness: 60, page_number: false } })
  expect(s.unmocked).toEqual([])
})
