import { expect, test, type Page } from '@playwright/test'

import { mockManga, SERIES, W } from './savedMangaMocks'

// Saved manga (#/manga): chapters saved as CBZ files, listed and read in the
// app, and the PC-only save folder card. Every /api call is mocked
// (savedMangaMocks.ts); a catch-all aborts anything else and each test checks
// nothing fell through.

const label = (page: Page) => page.getByTestId('comic-page-label')

test('lists saved series, reads a chapter, continues where it left off', async ({ page }) => {
  const s = await mockManga(page)
  await page.goto('/#/manga')
  // No rail item of its own: Library tools is current here.
  await expect(page.getByRole('link', { name: 'Library tools', exact: true })).toHaveAttribute('aria-current', 'page')
  await expect(page.getByRole('heading', { name: 'Saved manga' })).toBeVisible()
  const list = page.getByRole('list', { name: 'Saved series' })
  await expect(list).toContainText('MangaK · 2 chapters · last saved 2 min ago')
  // Nothing read yet: no Continue.
  await expect(list.getByRole('link', { name: 'Continue' })).toHaveCount(0)

  await list.getByRole('link', { name: 'Chapters' }).click()
  await expect(page).toHaveURL('/#/manga/MangaK/Test%20Camp')
  await expect(page.getByRole('heading', { name: SERIES })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Continue from another site…' })).toHaveAttribute('href', '#/move-series?kind=saved&source=MangaK&series=Test%20Camp')
  await page.getByRole('link', { name: 'Start reading' }).click()

  await expect(page).toHaveURL(/#\/manga\/MangaK\/Test%20Camp\/0001%20Chapter%201\?page=1$/)
  await expect(label(page)).toHaveText('Page 1 of 4')
  await expect(page.getByTestId('comic-page')).toHaveCount(4)
  await expect(page.getByTestId('comic-page').first().locator('img')).toHaveAttribute('width', String(W))
  await page.keyboard.press('ArrowRight')
  await expect(label(page)).toHaveText('Page 2 of 4')
  await expect(page).toHaveURL(/page=2$/)
  await expect.poll(() => s.images.includes('0001 Chapter 1:3')).toBe(true)

  // Back to the list: Continue goes to chapter 1, page 2.
  await page.goto('/#/manga')
  await page.getByRole('list', { name: 'Saved series' }).getByRole('link', { name: 'Continue' }).click()
  await expect(page).toHaveURL(/0001%20Chapter%201\?page=2$/)
  await expect(label(page)).toHaveText('Page 2 of 4')

  // A page turn at a time from "Aa": the desktop window is landscape and wide, so page 2 comes with page 3.
  // At the last page the next chapter is offered.
  await page.getByRole('button', { name: 'View settings' }).click()
  await page.getByLabel('Reading mode', { exact: true }).selectOption('paged')
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('comic-page')).toHaveCount(2)
  await expect(label(page)).toHaveText('Pages 2–3 of 4')
  await expect(page.getByRole('link', { name: 'Next chapter' })).toHaveCount(0)
  await page.keyboard.press('End')
  await expect(label(page)).toHaveText('Page 4 of 4')
  await page.getByRole('link', { name: 'Next chapter' }).click()
  await expect(page).toHaveURL(/0002%20Chapter%202\?page=1$/)
  await expect(label(page)).toHaveText('Page 1 of 3')
  // The view setting is kept for the series.
  await expect(page.getByTestId('comic-page')).toHaveCount(1)

  // Chapter 2 was only opened, not read: Continue stays where the reader left chapter 1.
  await page.getByRole('navigation', { name: 'Breadcrumb' }).getByRole('link', { name: SERIES }).click()
  await expect(page.getByRole('list', { name: 'Chapters' })).toContainText('Chapter 1 · reading, page 4')
  expect(s.unmocked).toEqual([])
})

const continueLink = (page: Page) => page.getByRole('list', { name: 'Saved series' }).getByRole('link', { name: 'Continue' })

test('paged reading shows two pages, right page first for right to left, and Always one page is kept', async ({ page }) => {
  const s = await mockManga(page)
  await page.goto('/#/manga/MangaK/Test%20Camp/0001%20Chapter%201?page=1')
  await page.getByRole('button', { name: 'View settings' }).click()
  await page.getByLabel('Reading mode', { exact: true }).selectOption('paged')
  await page.getByLabel('Right to left', { exact: true }).check()
  await page.keyboard.press('Escape')
  const figs = page.getByTestId('comic-page')
  // The first page stands alone like a cover.
  await expect(figs).toHaveCount(1)
  await page.keyboard.press('ArrowLeft')
  await expect(figs).toHaveCount(2)
  await expect(label(page)).toHaveText('Pages 2–3 of 4')
  const shown = await figs.evaluateAll((els) => els.map((e) => ({ n: e.getAttribute('data-page'), x: e.getBoundingClientRect().x })))
  expect(shown.map((f) => f.n)).toEqual(['3', '2'])
  expect(shown[0].x).toBeLessThan(shown[1].x)
  // Narrow pages meet at the spine rather than floating mid-half.
  const inner = await figs.locator('.comic-page-inner').evaluateAll((els) => els.map((e) => e.getBoundingClientRect()))
  expect(inner[1].left - inner[0].right).toBeLessThan(2)
  // The pager's Next turns a whole spread (2–3 to 4), not one page number.
  await page.getByRole('button', { name: 'Next page' }).click()
  await expect(label(page)).toHaveText('Page 4 of 4')
  await expect(page).toHaveURL(/page=4$/)
  await page.getByRole('button', { name: 'Previous page' }).click()
  await expect(label(page)).toHaveText('Pages 2–3 of 4')

  await page.getByRole('button', { name: 'View settings' }).click()
  await page.getByLabel('Double page', { exact: true }).selectOption('single')
  await page.keyboard.press('Escape')
  await expect(figs).toHaveCount(1)
  expect(JSON.parse((await page.evaluate(() => localStorage.getItem('baihe.pref.manga.view.MangaK/Test Camp')))!)).toMatchObject({ spread: 'single' })
  expect(s.unmocked).toEqual([])
})

test('opening a chapter without moving leaves Continue where it was', async ({ page }) => {
  const s = await mockManga(page)
  await page.goto('/#/manga/MangaK/Test%20Camp/0001%20Chapter%201?page=2')
  await expect(label(page)).toHaveText('Page 2 of 4')
  await page.keyboard.press('ArrowRight')
  await expect(label(page)).toHaveText('Page 3 of 4')

  // Peek at the start of chapter 1 and at chapter 2, touching nothing.
  await page.goto('/#/manga/MangaK/Test%20Camp/0002%20Chapter%202?page=1')
  await expect(label(page)).toHaveText('Page 1 of 3')
  await page.goto('/#/manga/MangaK/Test%20Camp/0001%20Chapter%201?page=1')
  await expect(label(page)).toHaveText('Page 1 of 4')
  await page.goto('/#/manga')
  await expect(continueLink(page)).toHaveAttribute('href', /0001%20Chapter%201\?page=3$/)
  expect(s.unmocked).toEqual([])
})

test('pages without dimensions: Continue follows a wheel scroll, not the placeholder layout', async ({ page }) => {
  const s = await mockManga(page)
  await page.route(/\/api\/saved-comics\/pages\?/, (route) => route.fulfill({
    json: {
      chapter: '0001 Chapter 1', title: 'Chapter 1', number: 1, source: 'MangaK', series: 'Test Camp',
      pages: [1, 2, 3, 4].map((n) => ({ page: n, width: null, height: null })),
      prev_chapter: null, next_chapter: null,
    },
  }))
  await page.goto('/#/manga/MangaK/Test%20Camp/0001%20Chapter%201?page=1')
  await expect(page.getByTestId('comic-page')).toHaveCount(4)
  await expect(page.getByTestId('comic-page').first().locator('img')).not.toHaveAttribute('width', /.+/)
  await expect(page.getByTestId('comic-page').first()).toBeVisible()
  // Before any scroll nothing is saved, whatever the layout puts mid-screen.
  const saved = () => page.evaluate(() => Object.keys(localStorage).filter((k) => k.includes('manga.last.')).length)
  expect(await saved()).toBe(0)

  await page.mouse.move(200, 300)
  await page.mouse.wheel(0, 1500)
  await expect.poll(saved).toBe(1)
  expect(s.unmocked).toEqual([])
})

// A scroll callback that lands after the user left (the router re-renders a
// moment after hashchange) must not rewrite the hash back to the reader.
test('leaving the reader mid-scroll stays on the list', async ({ page }) => {
  const s = await mockManga(page)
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
  await page.goto('/#/manga/MangaK/Test%20Camp/0001%20Chapter%201?page=1')
  await expect(label(page)).toHaveText('Page 1 of 4')
  await page.evaluate(() => {
    const w = window as unknown as { __io: IntersectionObserverCallback[] }
    window.location.hash = '#/manga'
    const target = document.querySelector('[data-page="4"]')!
    w.__io[w.__io.length - 1]([{ isIntersecting: true, target } as unknown as IntersectionObserverEntry], null as never)
  })
  await expect(page.getByRole('list', { name: 'Saved series' })).toBeVisible()
  await expect(page).toHaveURL('/#/manga')
  expect(s.unmocked).toEqual([])
})

test('the empty list points to Sources', async ({ page }) => {
  const s = await mockManga(page, { empty: true })
  await page.goto('/#/manga')
  await expect(page.getByTestId('manga-empty')).toContainText('No saved chapters yet')
  await expect(page.getByTestId('manga-empty').getByRole('link', { name: 'Online' })).toHaveAttribute('href', '#/sources')
  await expect(page.getByRole('region', { name: 'Save folder' })).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})
