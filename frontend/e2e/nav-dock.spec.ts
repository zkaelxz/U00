import { expect, test, type Page } from '@playwright/test'

import { runClock } from './mockHelpers'
import { sampleJobs } from './jobsMenuMocks'

test('the nav switches between a floating pill, a docked rail and a minimized rail, and remembers it', async ({ page }) => {
  await page.goto('/#/jobs')
  const rail = page.locator('.app-rail')
  await expect(rail).toBeVisible()
  await expect(rail).not.toHaveClass(/is-docked/)
  await page.getByRole('button', { name: 'Dock menu' }).click()
  await expect(rail).toHaveClass(/is-docked/)
  await expect(rail.getByText('Baihe Studio')).toBeVisible()
  const box = await rail.boundingBox()
  expect(box?.x).toBe(0)
  expect(box?.height).toBeGreaterThanOrEqual(page.viewportSize()!.height - 1)
  await page.getByRole('button', { name: 'Collapse menu' }).click()
  await expect(rail).toHaveClass(/is-minimized/)
  expect((await rail.boundingBox())?.width).toBeLessThan(80)
  await page.reload()
  await expect(page.locator('.app-rail')).toHaveClass(/is-minimized/)
  await page.getByRole('button', { name: 'Expand menu' }).click()
  await expect(page.locator('.app-rail')).not.toHaveClass(/is-minimized/)
  await page.getByRole('button', { name: 'Float menu' }).click()
  await expect(page.locator('.app-rail')).not.toHaveClass(/is-docked/)
})

test('a floating pill that was clicked collapses shortly after the pointer leaves, without a click on the page', async ({ page }) => {
  await page.goto('/#/jobs')
  const rail = page.locator('.app-rail')
  const rest = (await rail.boundingBox())!.width
  await rail.hover()
  await rail.getByRole('link').nth(1).click()
  await expect(rail).toHaveClass(/is-open/)
  await page.mouse.move(700, 400)
  await expect(rail).not.toHaveClass(/is-open/)
  await expect.poll(async () => (await rail.boundingBox())!.width).toBeLessThanOrEqual(rest + 1)
})

test('keyboard focus keeps the floating pill open and tapping outside closes it', async ({ page }) => {
  await page.clock.install()
  await page.goto('/#/jobs')
  const rail = page.locator('.app-rail')
  await rail.getByRole('link').first().focus()
  await page.keyboard.press('Tab')
  await expect(rail).toHaveClass(/is-open/)
  await runClock(page, 5_000)
  await expect(rail).toHaveClass(/is-open/)
  await page.mouse.click(700, 400)
  await expect(rail).not.toHaveClass(/is-open/)
})

// The docked open menu (left or right, not minimized) is a list of labelled rows with a small icon each, an open title row of its own, a quiet 0 beside Jobs.
const docked = (mode: 'docked' | 'float' | 'minimized') => async ({ page }: { page: Page }) => {
  await page.addInitScript((m) => localStorage.setItem('baihe.navDock', m), mode)
}
const transparent = 'rgba(0, 0, 0, 0)'

test('docked, the menu is 216px wide with the page to its right, and each row has a small icon', async ({ page }) => {
  await docked('docked')({ page })
  await page.setViewportSize({ width: 1280, height: 900 })
  await page.goto('/#/library')
  const rail = page.locator('.app-rail')
  await expect(rail).toHaveClass(/is-listed/)
  const box = (await rail.boundingBox())!
  // Drawn at a 15px root; the menu is in rem, so it grows with the larger text on a wide window.
  const scale = (await page.evaluate(() => parseFloat(getComputedStyle(document.documentElement).fontSize))) / 15
  expect(Math.round(box.width)).toBe(Math.round(216 * scale))
  // The header is the first thing in the page column: it starts clear of the menu.
  expect((await page.locator('.app-header').boundingBox())!.x).toBeGreaterThanOrEqual(box.width)
  // Every row shows its icon at 18px; the label stays the link's accessible name (the icon is aria-hidden).
  const rows = await rail.locator('nav a:not(.rail-title)').count()
  await expect(rail.locator('nav a:not(.rail-title) svg:visible')).toHaveCount(rows)
  const icon = (await rail.locator('nav a svg').first().boundingBox())!
  expect([Math.round(icon.width), Math.round(icon.height)]).toEqual([18, 18])
  await expect(rail.getByRole('link', { name: 'Library', exact: true })).toBeVisible()
  await expect(rail.locator('nav a').first()).toBeVisible()
  const mark = (await rail.locator('.rail-brand-mark').boundingBox())!
  expect([Math.round(mark.width), Math.round(mark.height)]).toEqual([30, 30])
  await expect(rail.getByText('Baihe Studio')).toBeVisible()
  // The group names are small, bold and muted; the rows are full-colour text. A group name sits 12px above its first row and 2px over it, set in from the row text by the same 10px.
  const heading = rail.getByRole('heading', { name: 'Tools' })
  await expect(heading).toHaveCSS('font-weight', '600')
  await expect(heading).toHaveCSS('padding', '12px 10px 2px')
  await expect(heading).toHaveCSS('margin-top', '0px')
})

test('docked, the current row is highlighted: the title row on a title, Library on the library', async ({ page }) => {
  await docked('docked')({ page })
  await page.setViewportSize({ width: 1280, height: 900 })
  const rail = page.getByRole('navigation', { name: 'Main' })
  const library = rail.getByRole('link', { name: 'Library', exact: true })
  await page.goto('/#/drama/2/review')
  const title = page.getByTestId('rail-title')
  await expect(title).toHaveAttribute('aria-current', 'page')
  await expect(title).not.toHaveCSS('background-color', transparent)
  await expect(title).toHaveCSS('font-weight', '600')
  await expect(title.locator('.rail-title-mark')).toBeHidden()
  await expect(library).not.toHaveAttribute('aria-current', 'page')
  await expect(library).toHaveCSS('background-color', transparent)
  await page.goto('/#/library')
  await expect(library).toHaveAttribute('aria-current', 'page')
  await expect(library).not.toHaveCSS('background-color', transparent)
})

test('docked, Jobs shows a quiet 0 that is not part of its name, and the running count once a job runs', async ({ page }) => {
  await docked('docked')({ page })
  await page.setViewportSize({ width: 1280, height: 900 })
  let items: ReturnType<typeof sampleJobs> = []
  await page.route((u) => u.pathname === '/api/jobs', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items }) }))
  await page.goto('/#/library')
  const jobs = page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Jobs', exact: true })
  await expect(jobs).toBeVisible()
  await expect(jobs.getByTestId('rail-jobs-zero')).toHaveText('0')
  await expect(page.getByTestId('rail-jobs-count')).toHaveCount(0)
  items = sampleJobs().filter((j) => j.status === 'running')
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(page.getByTestId('rail-jobs-count')).toHaveText('1')
  await expect(page.getByTestId('rail-jobs-zero')).toHaveCount(0)
})

test('docked, the two bottom rows are plain bold rows with icons: Collapse menu, then Float menu', async ({ page }) => {
  await docked('docked')({ page })
  await page.setViewportSize({ width: 1280, height: 900 })
  await page.goto('/#/library')
  const minimize = page.getByRole('button', { name: 'Collapse menu' })
  const float = page.getByRole('button', { name: 'Float menu' })
  await expect(minimize).toHaveText('Collapse menu')
  await expect(float).toHaveText('Float menu')
  const rowSize = await page.locator('.app-rail nav a').first().evaluate((el) => getComputedStyle(el).fontSize)
  for (const button of [minimize, float]) {
    await expect(button).toHaveCSS('font-size', rowSize)
    await expect(button).toHaveCSS('font-weight', '600')
    await expect(button).toHaveCSS('border-top-width', '0px')
    expect(Math.round((await button.boundingBox())!.height)).toBeGreaterThanOrEqual(44)
    await expect(button.locator('svg')).toBeVisible()
  }
})

test('floating and minimized keep their icons', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 })
  await page.addInitScript(() => localStorage.setItem('baihe.navDock', 'float'))
  await page.goto('/#/drama/2/review')
  const rail = page.locator('.app-rail')
  await expect(rail).not.toHaveClass(/is-listed/)
  await expect(rail.locator('nav a svg:visible').first()).toBeVisible()
  // The mark that shows the open title is still there in the other modes.
  await expect(page.getByTestId('rail-title').locator('.rail-title-mark')).toBeVisible()
  await page.getByRole('button', { name: 'Dock menu' }).click()
  await page.getByRole('button', { name: 'Collapse menu' }).click()
  await expect(rail).toHaveClass(/is-minimized/)
  await expect(rail).not.toHaveClass(/is-listed/)
  await expect(rail.locator('nav a svg:visible').first()).toBeVisible()
  await expect(rail.getByTestId('rail-jobs-zero')).toHaveCount(0)
})

// Tablet widths: the floating pill shows icons only and touch cannot hover, so its brand mark is a Menu button.
test.describe('tablet widths, touch', () => {
  test.use({ hasTouch: true })

  test('at 1000px a tap on Menu opens the labelled panel; the page, Esc and navigating close it', async ({ page }) => {
    await page.setViewportSize({ width: 1000, height: 700 })
    await page.goto('/#/jobs')
    const rail = page.locator('.app-rail')
    const menu = rail.getByRole('button', { name: 'Menu', exact: true })
    await expect(menu).toHaveAttribute('aria-expanded', 'false')
    const size = (await menu.boundingBox())!
    expect(Math.min(size.width, size.height)).toBeGreaterThanOrEqual(44)
    await menu.tap()
    await expect(menu).toHaveAttribute('aria-expanded', 'true')
    await expect.poll(async () => (await rail.boundingBox())!.width).toBeGreaterThan(200)
    await page.touchscreen.tap(700, 400)
    await expect(rail).not.toHaveClass(/is-open/)
    await expect(menu).toBeFocused()
    await menu.tap()
    await page.keyboard.press('Escape')
    await expect(rail).not.toHaveClass(/is-open/)
    await expect(menu).toBeFocused()
    await menu.tap()
    await rail.getByRole('link', { name: 'Library', exact: true }).tap()
    await expect(page).toHaveURL(/#\/library/)
    await expect(rail).not.toHaveClass(/is-open/)
    await expect(menu).toBeFocused()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  })

  test('at 768px Menu opens the drawer with every page named', async ({ page }) => {
    await page.setViewportSize({ width: 768, height: 1024 })
    await page.goto('/#/jobs')
    const menu = page.locator('.app-rail').getByRole('button', { name: 'Menu', exact: true })
    await menu.tap()
    const drawer = page.getByRole('dialog', { name: 'Main menu' })
    await expect(drawer.getByRole('link', { name: 'Library', exact: true })).toBeVisible()
    await expect(drawer.getByRole('link', { name: 'Settings', exact: true })).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(drawer).toBeHidden()
    await expect(menu).toBeFocused()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  })
})

test('Tab reaches Menu first and shows a ring, Enter toggles it, and reduced motion stops the slide', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 1000, height: 700 })
  await page.goto('/#/jobs')
  const rail = page.locator('.app-rail')
  const menu = rail.getByRole('button', { name: 'Menu', exact: true })
  await expect(menu).toBeVisible()
  await page.getByRole('link', { name: 'Skip to content' }).focus()
  await page.keyboard.press('Tab')
  await expect(menu).toBeFocused()
  await expect(menu).toHaveCSS('outline-style', 'solid')
  await expect(rail).toHaveCSS('transition-duration', '0s')
  await page.keyboard.press('Enter')
  await expect(rail).toHaveClass(/is-open/)
  await page.keyboard.press('Enter')
  await expect(rail).not.toHaveClass(/is-open/)
})
