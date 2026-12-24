import { execFileSync } from 'node:child_process'
import path from 'node:path'

import { expect, test } from './fixtures'
import { hitHeight, installHitArea } from './hitArea'
import { openTab, unfoldTools } from './reviewFolds'
import { openReviewFilters, openReviewMore } from './reviewToolbar'
import { clearDrama3Lines, clearReviewResults, seedReviewResults } from './reviewResultsSeed'
import { seedVideo } from './playerMocks'
import { e2eLibraryDir } from './e2eLibrary'

const repoRoot = path.resolve(process.cwd(), '..')
const libraryDir = e2eLibraryDir(repoRoot)

test.afterAll(() => {
  clearReviewResults()
  clearDrama3Lines()
})

test('phone: every group fits the width, light and dark', async ({ page }) => {
  seedReviewResults()
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme })
    await page.goto('about:blank')
    await page.goto('/#/drama/3/review')
    for (const tab of ['Look for problems', 'Change many lines', 'Records', 'Finish']) {
      await openTab(page, tab)
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), `${tab} ${scheme}`).toBe(true)
    }
  }
})

test('phone: the four group names show whole at 390 and 320 wide, wrapping rather than cut', async ({ page }) => {
  seedReviewResults()
  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 844 })
    await page.goto('about:blank')
    await page.goto('/#/drama/3/review')
    const tablist = page.getByRole('tablist', { name: 'Review tools' })
    await expect(page.locator('.review-toolbox-fold')).toBeVisible()
    await unfoldTools(page)
    await expect(tablist.getByRole('tab')).toHaveText([/^Look for problems/, /^Change many lines/, /^Records/, /^Finish/])
    const fit = await tablist.evaluate((list) => ({
      row: list.scrollWidth <= list.clientWidth,
      tabs: [...list.querySelectorAll<HTMLElement>('[role="tab"]')].map((t) => {
        const r = t.getBoundingClientRect()
        const box = list.getBoundingClientRect()
        return { label: t.textContent, inside: r.left >= box.left - 1 && r.right <= box.right + 1, whole: t.scrollWidth <= t.clientWidth + 1 }
      }),
    }))
    expect(fit.row, `${width}: the tab row scrolls sideways`).toBe(true)
    for (const t of fit.tabs) expect(t, `${width}: ${t.label}`).toMatchObject({ inside: true, whole: true })
  }
})

test('phone: once scrolled the sticky area shrinks and at least 8 lines show', async ({ page }) => {
  test.skip(!seedVideo(), 'OpenCV is not installed, so there is no test video')
  execFileSync(process.env.PYTHON ?? 'python', ['-c', `import db
db.configure_library_dir(${JSON.stringify(libraryDir)})
from core import Line
db.save_lines(3, [Line(idx=i, start=i*2.0, end=i*2.0+1.5, zh=f'第{i}句', en=f'Line number {i} translated text') for i in range(60)])`], { cwd: repoRoot })
  await page.goto('/#/drama/3/review')
  await page.locator('.review-line:not(.review-skeleton)').first().waitFor()
  const sticky = () =>
    page.evaluate(() => (document.querySelector('.review-toolbar') as HTMLElement).getBoundingClientRect().bottom / innerHeight)
  expect(await sticky()).toBeGreaterThan(0.3)
  await page.mouse.wheel(0, 900)
  await expect(page.locator('.review-toolbar.is-collapsed')).toBeVisible()
  await expect.poll(sticky).toBeLessThan(0.25)
  // Lines at least half in the space between the sticky area and the bottom edit bar.
  const visible = await page.evaluate(() => {
    const top = (document.querySelector('.review-toolbar') as HTMLElement).getBoundingClientRect().bottom
    const bar = document.querySelector('.review-editbar') as HTMLElement | null
    const bottom = bar ? bar.getBoundingClientRect().top : innerHeight
    return [...document.querySelectorAll('.review-line:not(.review-skeleton)')].filter((e) => {
      const r = e.getBoundingClientRect()
      const mid = (r.top + r.bottom) / 2
      return mid >= top && mid <= bottom
    }).length
  })
  expect(visible).toBeGreaterThanOrEqual(8)
  // The player keeps its place in the page: scrolling back restores the full bar.
  await page.mouse.wheel(0, -2000)
  await expect(page.locator('.review-toolbar.is-collapsed')).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
})

test('phone: a tap on the (i) above the filters explains each count, and a second tap closes it', async ({ page }) => {
  seedReviewResults()
  await page.goto('/#/drama/3/review')
  const sheet = await openReviewFilters(page)
  const button = sheet.getByRole('button', { name: 'Help: What the counts mean' })
  await button.tap()
  const help = page.getByRole('tooltip').filter({ hasText: 'Not checked:' })
  await expect(help).toBeVisible()
  await button.tap()
  await expect(help).toBeHidden()
})

test('phone: Find and replace… leads More\'s tools; it opens with the cursor in Find, and closing goes back to More', async ({ page }) => {
  seedReviewResults()
  await page.goto('/#/drama/3/review')
  const sheet = await openReviewMore(page)
  const tools = sheet.getByRole('region', { name: 'Tools' })
  await expect(tools.getByRole('button').first()).toHaveText('Find and replace…')
  await tools.getByRole('button', { name: 'Find and replace…' }).tap()
  await expect(sheet).toBeHidden()
  const panel = page.getByRole('region', { name: 'Find and replace' })
  await expect(panel.getByLabel('Find', { exact: true })).toBeFocused()
  await expect(panel.getByLabel('Find', { exact: true })).toBeInViewport({ ratio: 1 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await panel.getByRole('button', { name: 'Close' }).tap()
  await expect(panel).toHaveCount(0)
  await expect(page.locator('.review-toolbar').getByRole('button', { name: 'More', exact: true })).toBeFocused()
})

test('phone: the tools wait behind one button that names Coverage\'s notes; More goes to them, and Back to lines returns to the open line', async ({ page }) => {
  await installHitArea(page)
  seedReviewResults()
  execFileSync(process.env.PYTHON ?? 'python', ['-c', `import db
db.configure_library_dir(${JSON.stringify(libraryDir)})
from core import Line
db.save_lines(3, [Line(idx=i, start=i*2.0, end=i*2.0+1.5, zh=f'第{i}句', en=f'Line number {i} translated text') for i in range(60)])`], { cwd: repoRoot })
  await page.goto('/#/drama/3/review')
  const fold = page.getByRole('button', { name: /^Checks and tools/ })
  const tabs = page.getByRole('tablist', { name: 'Review tools' })
  const back = page.getByRole('button', { name: 'Back to lines' })
  await expect(fold).toHaveText(/^Checks and tools · \d+ coverage notes? ▾$/)
  await expect(fold).toHaveAttribute('aria-expanded', 'false')
  await expect(tabs).toBeHidden()
  await expect(back).toHaveCount(0)
  expect(await hitHeight(fold)).toBeGreaterThanOrEqual(44)
  const line = page.locator('.review-line').filter({ has: page.locator('.review-idx', { hasText: /^#20$/ }) })
  await line.getByTestId('line-en').tap()
  await expect(line).toHaveAttribute('aria-current', 'true')

  const sheet = await openReviewMore(page)
  const entry = sheet.locator('.review-more-sheet').getByRole('button').first()
  await expect(entry).toHaveText('Checks and tools')
  expect(await hitHeight(entry)).toBeGreaterThanOrEqual(44)
  await entry.tap()
  await expect(sheet).toBeHidden()
  await expect(fold).toHaveAttribute('aria-expanded', 'true')
  await expect(fold).toHaveText('Checks and tools ▴')
  await expect(fold).toBeFocused()
  await expect(tabs).toBeInViewport({ ratio: 1 })
  // Not under the sticky header or the line bar: a tap in its middle reaches it.
  expect(await fold.evaluate((b) => {
    const r = b.getBoundingClientRect()
    return b.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2))
  })).toBe(true)

  // A choice made in the tools survives folding them.
  await openTab(page, 'Change many lines')
  await fold.tap()
  await expect(tabs).toBeHidden()
  await fold.tap()
  await expect(tabs.getByRole('tab', { name: 'Change many lines' })).toHaveAttribute('aria-selected', 'true')

  expect(await hitHeight(back)).toBeGreaterThanOrEqual(44)
  await back.tap()
  await expect(line).toBeFocused()
  await expect(line).toBeInViewport({ ratio: 1 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)

  // With no line to go to, it goes to the top, where the search that found none is.
  await page.locator('.review-search-toggle').tap()
  await page.getByPlaceholder('Search lines').fill('no such line')
  await expect(page.locator('.review-line')).toHaveCount(0)
  await page.evaluate(() => window.scrollTo(0, 150))
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(150)
  await back.tap()
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0)
})
