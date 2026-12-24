import { expect, test } from './fixtures'
import { openSettingsGroups } from './settingsNav'
import { mockImports } from './sourcesImportMocks'
import { mockSources, openReadableSeries } from './sourcesMocks'

const rail = (page: import('@playwright/test').Page) => page.locator('.app-rail')

test('the nav stays on the left until a position is saved, and a saved one survives a reload', async ({ page }) => {
  await page.goto('/#/jobs')
  const viewport = page.viewportSize()!
  let box = (await rail(page).boundingBox())!
  expect(box.x).toBeLessThan(40)

  for (const position of ['right', 'top', 'bottom'] as const) {
    await page.evaluate((p) => localStorage.setItem('baihe.navPosition', p), position)
    await page.reload()
    box = (await rail(page).boundingBox())!
    if (position === 'right') expect(box.x + box.width).toBeGreaterThan(viewport.width - 40)
    else {
      expect(box.width).toBeGreaterThan(box.height)
      if (position === 'top') expect(box.y).toBeLessThan(40)
      else expect(box.y + box.height).toBeGreaterThan(viewport.height - 40)
    }
  }
})

test('a horizontal nav keeps every item reachable and the page clear of it', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('baihe.navPosition', 'top'))
  await page.goto('/#/jobs')
  await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Jobs', exact: true })).toHaveAttribute('aria-current', 'page')
  await page.getByRole('button', { name: 'Dock menu' }).click()
  const bar = (await rail(page).boundingBox())!
  expect(bar.x).toBe(0)
  // Edge to edge, less a classic scrollbar if the page has one.
  expect(bar.width).toBeGreaterThan(page.viewportSize()!.width - 20)
  const main = (await page.locator('#main-content').boundingBox())!
  expect(main.y).toBeGreaterThanOrEqual(bar.y + bar.height - 1)
})

test('Settings > Display moves the nav and remembers it', async ({ page }) => {
  await page.goto('/#/settings')
  await openSettingsGroups(page, 'My account and look')
  await page.getByLabel('Nav position').selectOption('bottom')
  const box = (await rail(page).boundingBox())!
  expect(box.y + box.height).toBeGreaterThan(page.viewportSize()!.height - 40)
  await page.reload()
  await openSettingsGroups(page, 'My account and look')
  await expect(page.getByLabel('Nav position')).toHaveValue('bottom')
})

test('the Library selection bar stays clear of a docked nav at every edge', async ({ page }) => {
  const overlaps = (a: { x: number; y: number; width: number; height: number }, b: typeof a) =>
    a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height
  await page.goto('/#/library')
  for (const position of ['left', 'right', 'top', 'bottom'] as const) {
    for (const dock of ['docked', 'minimized', 'float'] as const) {
      await page.evaluate(([p, d]) => {
        localStorage.setItem('baihe.navPosition', p)
        localStorage.setItem('baihe.navDock', d)
      }, [position, dock])
      await page.reload()
      await page.getByRole('button', { name: 'Select', exact: true }).click()
      const bar = (await page.locator('.selection-bar.wide').boundingBox())!
      const nav = (await rail(page).boundingBox())!
      expect(overlaps(bar, nav), `${position}, ${dock}`).toBe(false)
      expect(bar.x, `${position}, ${dock}`).toBeGreaterThanOrEqual(0)
      expect(bar.x + bar.width, `${position}, ${dock}`).toBeLessThanOrEqual(page.viewportSize()!.width)
    }
  }
})

test('Start and Import on an online series stay above a menu docked at the bottom', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('baihe.navPosition', 'bottom')
    localStorage.setItem('baihe.navDock', 'docked')
  })
  await mockImports(page, await mockSources(page))
  await openReadableSeries(page)
  const start = page.getByRole('link', { name: 'Start reading' })
  await expect(start).toBeVisible()
  // The docked menu is a few pixels taller than the room it reserves, so a button may touch its edge: hence the + 1.
  const nav = (await rail(page).boundingBox())!
  const startBox = (await start.boundingBox())!
  expect(startBox.y + startBox.height).toBeLessThanOrEqual(nav.y + 1)
  const series = page.getByRole('region', { name: 'Series' })
  await series.getByRole('checkbox', { name: 'Chapter 5', exact: true }).check()
  const importBox = (await series.getByRole('button', { name: 'Import 1 chapter' }).boundingBox())!
  expect(importBox.y + importBox.height).toBeLessThanOrEqual(nav.y + 1)
})
