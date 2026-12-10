import { expect, test, type Page } from '@playwright/test'
import { openSettingsGroups } from './settingsNav'
import { hitHeight, installHitArea } from './hitArea'
import { expectNoSidewaysScroll } from './mockHelpers'

test.beforeEach(async ({ page }) => {
  await installHitArea(page)
})

// Phone project only (390x844, touch): each screen fits the width and its
// main touch targets are at least 44px tall.

async function expectTall(page: Page, selector: string) {
  const heights = await page.locator(selector).evaluateAll((els) =>
    els
      .filter((e) => (e as HTMLElement).offsetParent !== null)
      .map((e) => ({ h: window.hitHeight(e), text: (e.textContent ?? '').trim().slice(0, 40) })),
  )
  expect(heights.length, `no visible ${selector}`).toBeGreaterThan(0)
  for (const { h, text } of heights) expect(h, `${selector} "${text}"`).toBeGreaterThanOrEqual(44)
}

async function visiblePrimaries(page: Page) {
  return page.locator('.btn-primary').evaluateAll((els) =>
    els.filter((e) => (e as HTMLElement).offsetParent !== null).length,
  )
}

async function checkScreen(page: Page, extra: string[] = []) {
  await expectNoSidewaysScroll(page)
  await expectTall(page, '.app-header .menu-btn, .phone-bar a, .phone-bar button')
  for (const sel of extra) await expectTall(page, sel)
  if ((await visiblePrimaries(page)) > 0) await expectTall(page, '.btn-primary')
}

test('Library: cards, title opens the workspace', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('drama-count')).toBeVisible()
  await expect(page.locator('.drama-grid')).toBeVisible()
  await checkScreen(page, ['.drama-grid .drama-card', '.drama-card-foot .btn', '.phone-bar a', '.continue-item .btn'])
  await page.getByRole('region', { name: 'Titles' }).getByRole('link', { name: 'Signal', exact: true }).click()
  // No stage in the link: the workspace opens the drama's current stage, which depends on what
  // earlier specs on this worker's library left in it, so only one stage being current is checked.
  await expect(page).toHaveURL(/#\/drama\/\d+$/)
  await expect(page.locator('nav.stage-tabs a[aria-current="page"]')).toHaveCount(1)
})

for (const stage of ['source', 'translate', 'review', 'export']) {
  test(`Workspace ${stage} stage`, async ({ page }) => {
    await page.goto(`/#/drama/1/${stage}`)
    await expect(page.locator('nav.stage-tabs')).toBeVisible()
    await page.waitForLoadState('networkidle')
    await checkScreen(page, ['nav.stage-tabs a', '.workspace-header .ws-back'])
    // All four stages in one row: none cut off or pushed off-screen.
    const boxes = await page.locator('nav.stage-tabs a').evaluateAll((els) =>
      els.map((e) => { const r = e.getBoundingClientRect(); return { top: Math.round(r.top), right: r.right } }))
    expect(boxes).toHaveLength(4)
    expect(new Set(boxes.map((b) => b.top)).size).toBe(1)
    for (const b of boxes) expect(b.right).toBeLessThanOrEqual(390)
    // §3.3: the app header and Workspace header are compact enough that stage content starts by y=300.
    const contentTop = await page.locator('.ws-strip').evaluate((n) => {
      let s = n.nextElementSibling
      while (s && s.getBoundingClientRect().height === 0) s = s.nextElementSibling
      return s ? s.getBoundingClientRect().top : Infinity
    })
    expect(contentTop).toBeLessThanOrEqual(300)
  })
}

for (const [name, path] of [
  ['Settings', '/#/settings'],
  ['Diagnostics', '/#/diagnostics'],
]) {
  test(`${name} page`, async ({ page }) => {
    await page.goto(path)
    await page.waitForLoadState('networkidle')
    await checkScreen(page)
  })
}

test('Library at 360px: no sideways scroll; Add, New title and Details open without it', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 })
  await page.goto('/')
  await expect(page.getByTestId('drama-count')).toBeVisible()
  await expectNoSidewaysScroll(page)
  await page.getByRole('button', { name: 'Filters' }).click()
  await expectTall(page, '.segmented label')
  await page.getByRole('button', { name: 'Close' }).click()
  // A phone's Library has no Add box: the bar's Find & Add opens its page, whose "Add a title by hand" comes back with New title open.
  await page.getByRole('navigation', { name: 'Quick' }).getByRole('link', { name: 'Find & Add', exact: true }).click()
  await expect(page).toHaveURL(/#\/make-subtitles$/)
  await expectNoSidewaysScroll(page)
  await page.getByRole('button', { name: 'Add a title by hand' }).click()
  await expect(page.getByRole('dialog', { name: 'New title' })).toBeVisible()
  await expectNoSidewaysScroll(page)
  await page.getByRole('button', { name: 'Close', exact: true }).click()
  await page.getByRole('button', { name: 'Details: Signal' }).click()
  const sheet = page.getByRole('dialog', { name: 'Signal' })
  // The details load after the sheet opens.
  await expect(sheet.getByRole('link', { name: 'Open workspace' })).toBeVisible()
  await expectTall(page, '.drama-detail-actions .btn')
  const box = await sheet.boundingBox()
  expect(box && Math.round(box.y + box.height)).toBe(800)
})

test('Jellyfin: the settings card fits a phone (labels on one line, full-width fields)', async ({ page }, info) => {
  // Mocked: connector on and set up, so every field and button is shown.
  await page.route('**/api/jellyfin/config', (route) =>
    route.fulfill({ json: { enabled: true, server_url: 'http://192.168.1.20:8096', library_dir: 'D:\\Media\\Dramas', key_configured: true } }))
  await page.goto('/#/settings')
  await openSettingsGroups(page, 'Alerts and connections')
  const card = page.getByRole('region', { name: 'Jellyfin' })
  await expect(card.getByTestId('jellyfin-key')).toHaveText('Set')
  await expectNoSidewaysScroll(page)
  await card.screenshot({ path: info.outputPath('jellyfin-phone.png') })
  const labels = await card.locator('.field-label-row label').evaluateAll((els) =>
    els.map((e) => {
      const lh = parseFloat(getComputedStyle(e).lineHeight) || 20
      return { text: e.textContent ?? '', lines: Math.round(window.hitHeight(e) / lh) }
    }),
  )
  expect(labels.length).toBeGreaterThanOrEqual(4)
  for (const { text, lines } of labels) expect(lines, `label "${text}" wraps`).toBeLessThanOrEqual(1)
  for (const input of await card.locator('input[type="url"], input[type="text"], input[type="password"], select').all()) {
    const box = await input.boundingBox()
    expect(box?.width ?? 0, 'field too narrow').toBeGreaterThanOrEqual(250)
  }
  for (const name of ['Save key', 'Remove key', 'Test connection', 'Scan library']) {
    expect(await hitHeight(card.getByRole('button', { name, exact: true })), name).toBeGreaterThanOrEqual(44)
  }
})
