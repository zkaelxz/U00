import { expect, test, type Page } from '@playwright/test'

import { openMenu } from './settingsNav'
import { mockAccess } from './sourcesAccessMocks'
import { NOVEL_PREVIEW, mockImports } from './sourcesImportMocks'
import { SERIES_LINKS, SILENT_SERIES, browseBox, mockMoves, mockSources, openLink, openManage, openReadableSeries, searchResult } from './sourcesMocks'
import { hitHeight, installHitArea, expectTargetsAtLeast44 } from './hitArea'
import { expectNoSidewaysScroll } from './mockHelpers'

test.beforeEach(async ({ page }) => {
  await installHitArea(page)
})

// Phone project (390x844, touch): the Sources page. Every Sources job and
// write is mocked (sourcesMocks.ts).

// Visible buttons, selects, text inputs and checkbox labels on the page are at least 44 px tall.
async function tallTargets(page: Page, rootSelector = '.sources-page') {
  await expectTargetsAtLeast44(
    page.locator(rootSelector),
    'button:not(.link):not(.field-help-btn):not(.toggle), select, input[type="search"], input[type="number"], .segmented label, .source-on, .setting-list > .field-item, .source-adult .field-item, .sources-back',
  )
}

// Many rows: no ancestor of the chapter list (or the list itself) is a scroll area with hidden rows.
async function noInnerScroll(page: Page) {
  const bad = await page.locator('.sources-chapters').evaluate((list) => {
    const out: string[] = []
    for (let e: Element | null = list; e && e !== document.documentElement; e = e.parentElement) {
      const oy = getComputedStyle(e).overflowY
      if ((oy === 'auto' || oy === 'scroll') && e.scrollHeight > e.clientHeight) out.push(e.className || e.tagName)
    }
    return out
  })
  expect(bad, 'inner vertical scroll area').toEqual([])
}

test('phone: series replaces results, ‹ Results restores them, no sideways scroll', async ({ page }) => {
  const s = await mockSources(page, { searchBody: { ...searchResult(12), errors: {} } })
  await page.goto('/#/sources')
  await browseBox(page).fill('Heaven')
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await expect(page.getByText(/Searching…/)).toBeVisible()
  s.search = 'done'
  await expect(page.getByText('12 results', { exact: true })).toBeVisible()
  await expectNoSidewaysScroll(page)
  await tallTargets(page)

  const opener = page.getByRole('button', { name: 'Open on Alpha Comics' }).nth(5)
  await opener.scrollIntoViewIfNeeded()
  await opener.click()
  const panel = page.getByRole('region', { name: 'Series' })
  await expect(panel.getByText('Alpha Comics · 124 chapters · Ongoing · Chinese')).toBeVisible()
  await expect(page.getByTestId('search-results')).toBeHidden()
  await expect(panel.getByRole('heading', { level: 2, name: 'Heaven Book 1' })).toBeFocused()
  await expectNoSidewaysScroll(page)
  await tallTargets(page)
  const more = panel.getByRole('button', { name: 'More' })
  expect((await hitHeight(more))).toBeGreaterThanOrEqual(44)
  await more.click()
  await expect(panel.getByRole('button', { name: 'Less' })).toBeVisible()

  // "‹ Results" at the top and again after the chapter list; use the bottom one.
  await expect(panel.getByRole('button', { name: '‹ Results' })).toHaveCount(2)
  await panel.getByRole('button', { name: '‹ Results' }).last().click()
  await expect(page.getByTestId('search-results')).toBeVisible()
  await expect(opener).toBeFocused()
  await expect(page.locator('img:not(.source-cover)')).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})

test('phone: download links are 44 px tall and wrap without sideways scroll', async ({ page }) => {
  const s = await mockSources(page, { searchBody: { ...searchResult(3), errors: {} }, seriesLinks: SERIES_LINKS })
  await page.goto('/#/sources')
  await browseBox(page).fill('Heaven')
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  s.search = 'done'
  await page.getByRole('button', { name: 'Open on Alpha Comics' }).first().click()
  const links = page.getByRole('region', { name: 'Series' }).getByRole('group', { name: 'Download links' })
  await links.scrollIntoViewIfNeeded()
  for (const name of ['百度网盘 (Baidu Pan) ↗', '蓝奏云 (Lanzou) ↗']) {
    expect((await hitHeight(links.getByRole('link', { name })))).toBeGreaterThanOrEqual(44)
  }
  await expect(links.getByText('roh1')).toBeVisible()
  await expectNoSidewaysScroll(page)
  expect(s.unmocked).toEqual([])
})

test('phone: the sites render as cards with 44 px toggles', async ({ page }) => {
  const s = await mockSources(page)
  const settings = await openManage(page)
  await expect(settings.locator('table')).toHaveCount(0)
  const cards = settings.locator('ul.source-cards > li:not([data-testid="extension-site-row"])')
  await expect(cards).toHaveCount(3)
  await expect(settings.getByTestId('extension-site-row')).toHaveCount(2)
  await expect(cards.first()).toContainText('Working')
  await expect(cards.nth(1)).toContainText('Signed in')
  await expect(settings.getByRole('switch', { name: 'On: Alpha Comics' })).toBeChecked()
  await expectNoSidewaysScroll(page)
  await tallTargets(page, '.sources-manage-panel')
  expect(s.unmocked).toEqual([])
})

test('phone: a failing source shows its plain-language reason, raw type in the tooltip', async ({ page }) => {
  const s = await mockSources(page)
  await mockAccess(page, s)
  const settings = await openManage(page)
  const card = settings.locator('ul.source-cards > li').nth(1)
  await card.getByRole('button', { name: 'Details: Beta Novels' }).click()
  const line = card.getByText(/Last failure .* \(site down\)/)
  await expect(line).toBeVisible()
  await expect(line).toHaveAttribute('title', 'Error type: SERVER_ERROR')
  await expect(card).not.toContainText('SERVER_ERROR')
  await expectNoSidewaysScroll(page)
  expect(s.unmocked).toEqual([])
})

test('phone: every drawer link is inside the viewport at 360 and 390 px', async ({ page }) => {
  const s = await mockSources(page)
  for (const width of [360, 390]) {
    await page.setViewportSize({ width, height: 844 })
    await page.goto('/#/sources')
    await openMenu(page)
    const links = page.getByRole('navigation', { name: 'Main' }).getByRole('link')
    await expect(links.first()).toBeVisible()
    for (const link of await links.all()) {
      const box = (await link.boundingBox())!
      expect(box.x, `${await link.textContent()} at ${width}`).toBeGreaterThanOrEqual(0)
      expect(box.x + box.width, `${await link.textContent()} at ${width}`).toBeLessThanOrEqual(width)
      expect(box.height).toBeGreaterThanOrEqual(44)
    }
    await expectNoSidewaysScroll(page)
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog', { name: 'Main menu' })).toBeHidden()
  }
  expect(s.unmocked).toEqual([])
})

// Import (S-4/S-5) on a phone: the link box, the preview card, the chapter
// checkboxes and the sticky Import bar all fit and have 44 px targets.
async function tallImportTargets(page: Page) {
  const small = await page.locator('.sources-page').evaluate((root) => {
    const sel = 'button:not(.link):not(.field-help-btn):not(.toggle), select, input[type="search"], input[type="text"], .sources-pick label, .sources-select-all, .sources-preview a, .sources-outcomes a'
    return [...root.querySelectorAll<HTMLElement>(sel)]
      .filter((e) => e.offsetParent !== null)
      .map((e) => ({ h: window.hitHeight(e), text: (e.textContent || e.getAttribute('aria-label') || e.tagName).trim().slice(0, 30) }))
      .filter((x) => x.h < 44)
  })
  expect(small).toEqual([])
}

test('phone: paste a chapter link, open the series, import from the sticky bar', async ({ page }) => {
  const s = await mockSources(page)
  await mockImports(page, s)
  await page.goto('/#/sources')
  const card = await openLink(page, 'https://alpha.example/a/c2')
  await expect(card.getByRole('heading', { name: 'Heaven Book 1' })).toBeVisible({ timeout: 15_000 })
  await expectNoSidewaysScroll(page)
  await tallImportTargets(page)

  await card.getByRole('button', { name: 'Open series' }).click()
  const panel = page.getByRole('region', { name: 'Series' })
  await expect(panel.getByRole('checkbox', { name: 'Chapter 2', exact: true })).toBeChecked({ timeout: 15_000 })
  await panel.getByRole('combobox', { name: 'Import into' }).selectOption({ label: 'Alpha Comic' })
  await panel.getByRole('checkbox', { name: 'Chapter 5', exact: true }).check()

  // The Import bar stays at the bottom of the screen while scrolling the list, all of it above the menu bar.
  const bar = panel.getByTestId('import-bar')
  await panel.getByRole('checkbox', { name: 'Chapter 40', exact: true }).scrollIntoViewIfNeeded()
  const menu = (await page.locator('.phone-bar').boundingBox())!
  const button = (await bar.getByRole('button', { name: 'Import 2 chapters' }).boundingBox())!
  expect(button.y + button.height, 'Import is under the menu bar').toBeLessThanOrEqual(menu.y)
  const box = (await bar.boundingBox())!
  expect(box.y + box.height, 'part of the Import bar is under the menu bar').toBeLessThanOrEqual(menu.y + 1)
  expect(box.y + box.height).toBeGreaterThan(844 - 120)
  await expectNoSidewaysScroll(page)
  await tallImportTargets(page)

  await bar.getByRole('button', { name: 'Import 2 chapters' }).click()
  await expect(panel.getByTestId('import-outcomes').getByText('1 imported · 1 already there · 1 failed')).toBeVisible({ timeout: 15_000 })
  await expectNoSidewaysScroll(page)
  await tallImportTargets(page)

  // With the menu moved to the top, the bar goes down to the edge of the screen.
  await page.evaluate(() => {
    localStorage.setItem('baihe.navPosition', 'top')
    dispatchEvent(new StorageEvent('storage', { key: 'baihe.navPosition' }))
  })
  await expect(page.locator('.app-shell')).toHaveClass(/nav-top/)
  await panel.getByRole('checkbox', { name: 'Chapter 40', exact: true }).scrollIntoViewIfNeeded()
  const edge = (await bar.boundingBox())!
  expect(edge.y + edge.height).toBeGreaterThan(844 - 2)
  expect(s.unmocked).toEqual([])
})

test('phone: the floating Start button keeps off the menu bar and the Import bar', async ({ page }) => {
  const s = await mockSources(page)
  const m = await mockImports(page, s, { importHold: true })
  await openReadableSeries(page)
  const start = page.getByRole('link', { name: 'Start reading' })
  await expect(start).toBeVisible()
  const menu = page.locator('.phone-bar')
  const box = (await start.boundingBox())!
  expect(box.y + box.height).toBeLessThanOrEqual((await menu.boundingBox())!.y)
  await menu.getByRole('button', { name: 'More' }).click()
  await expect(page.getByRole('dialog', { name: 'Main menu' })).toBeVisible()
  await page.keyboard.press('Escape')

  // An import still running when the page is opened again: nothing is ticked, but the bar with its Cancel is there.
  const panel = page.getByRole('region', { name: 'Series' })
  await panel.getByRole('combobox', { name: 'Import into' }).selectOption({ label: 'Alpha Comic' })
  m.importJob = 'running'
  await page.reload()
  await expect(panel.getByTestId('import-bar').getByRole('button', { name: 'Cancel' })).toBeVisible({ timeout: 15_000 })
  await expect(start).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})

test('phone: novel link preview and import, one column', async ({ page }) => {
  const s = await mockSources(page)
  await mockImports(page, s, { previewBody: NOVEL_PREVIEW })
  await page.goto('/#/sources')
  const card = await openLink(page, 'https://novels.example/book/5')
  await card.getByRole('combobox', { name: 'Import into' }).selectOption({ label: 'New title…' }, { timeout: 15_000 })
  await expect(card.getByRole('group', { name: 'New title' })).toBeVisible()
  await expectNoSidewaysScroll(page)
  await tallImportTargets(page)
  await card.getByRole('button', { name: 'Cancel' }).click()
  await card.getByRole('combobox', { name: 'Import into' }).selectOption({ label: 'Heaven Novel' })
  await card.getByRole('button', { name: 'Import text' }).click()
  await expect(card.getByTestId('url-import-result')).toBeVisible({ timeout: 15_000 })
  await expectNoSidewaysScroll(page)
  expect(s.unmocked).toEqual([])
})

test('open series with many rows scrolls with the page, no inner scrollbar', async ({ page }) => {
  const s = await mockSources(page, { searchBody: { ...searchResult(12), errors: {} }, series: 'done' })
  await page.goto('/#/sources')
  await browseBox(page).fill('Heaven')
  await browseBox(page).press('Enter')
  await expect(page.getByText(/Searching…/)).toBeVisible()
  s.search = 'done'
  await page.getByRole('button', { name: 'Open on Alpha Comics' }).first().click()
  const panel = page.getByRole('region', { name: 'Series' })
  await panel.getByRole('button', { name: 'Show all 124' }).click()
  await expect(panel.getByRole('heading', { level: 3, name: 'Extras' })).toBeVisible()
  await noInnerScroll(page)
  expect(await page.evaluate(() => document.documentElement.scrollHeight)).toBeGreaterThan(await page.evaluate(() => innerHeight))
})

test('phone: moving a series fits the screen, with Move in reach above the menu bar', async ({ page }) => {
  const s = await mockSources(page, { tracked: [SILENT_SERIES] })
  const moves = await mockMoves(page, s)
  await page.goto('/#/move-series?source=alpha&series=a0')
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await expect(page.getByText(/Asked 14 of 19 sites/)).toBeVisible()
  moves.finish()
  await expect(page.getByText('2 close matches')).toBeVisible()
  await expectNoSidewaysScroll(page)
  await tallTargets(page, '.move-page')

  await page.getByRole('button', { name: 'Compare: Heaven Book 1, Beta Novels' }).click()
  const move = page.getByRole('button', { name: 'Move Heaven Book 1' })
  await expect(move).toBeVisible()
  await expectNoSidewaysScroll(page)
  await tallTargets(page, '.move-page')
  expect(await hitHeight(page.locator('.move-choice label').last())).toBeGreaterThanOrEqual(44)
  // The review is longer than the screen, and the button shows without scrolling to its end.
  await page.evaluate(() => scrollTo(0, 0))
  expect(await page.evaluate(() => document.documentElement.scrollHeight - innerHeight)).toBeGreaterThan(0)
  const menu = (await page.locator('.phone-bar').boundingBox())!
  const button = (await move.boundingBox())!
  expect(button.y + button.height, 'Move is under the menu bar').toBeLessThanOrEqual(menu.y)
  expect(s.unmocked).toEqual([])
})

test('phone: a tracked series with a long title wraps, and its options stay inside the screen', async ({ page }) => {
  const title = `A very long tracked series title that would not fit on one line of a phone screen ${'LongUnbrokenWord'.repeat(6)}`
  const s = await mockSources(page, {
    tracked: [{ source: 'alpha', series_id: 'a0', title, url: '', drama_id: null, last_checked: 1, last_check_error: 'Timed out waiting for the site to answer, try again later.', save_cbz: false }],
  })
  await mockAccess(page, s)
  await page.goto('/#/following')
  const card = page.getByRole('list', { name: 'Online only' }).getByRole('listitem')
  const name = card.getByText(title, { exact: true })
  await expect(name).toBeVisible()
  const box = (await name.boundingBox())!
  expect(box.height, 'title wraps').toBeGreaterThan(30)
  expect(box.x + box.width, 'title inside the screen').toBeLessThanOrEqual(390)
  await expectNoSidewaysScroll(page)
  await card.getByRole('button', { name: `Options for ${title}` }).click()
  const sheet = page.getByRole('dialog', { name: title })
  await expect(sheet.getByRole('switch', { name: 'Save new chapters as CBZ' })).toBeVisible()
  // The confirm step carries the whole title.
  await sheet.getByRole('button', { name: `Untrack ${title}` }).click()
  expect(await sheet.evaluate((d) => d.scrollWidth - d.clientWidth), 'sheet scrolls sideways').toBeLessThanOrEqual(0)
  const cancel = (await sheet.getByRole('button', { name: 'Cancel', exact: true }).boundingBox())!
  expect(cancel.width, 'Cancel is not broken in two beside the long label').toBeGreaterThan(60)
  await tallTargets(page, 'dialog.sheet[open]')
  expect(s.unmocked).toEqual([])
})
