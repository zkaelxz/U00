import { expect, test } from '@playwright/test'

import { guardWrites, mockDiagnostics } from './diagnosticsConsolidateMocks'
import { diagTab, type DiagnosticsTabName } from './diagnosticsTabsNav'
import { enableDeveloperMode } from './sourceHelpers'

// Diagnostics (desktop): its panes listed down the left (the same Tabs component as Settings, with `side`), deep
// links that name a card, attention badges, and Reset library last and set apart.

const heading = (page: import('@playwright/test').Page, title: RegExp) =>
  page.locator('.diag-panel .section-flat-head .section-title, .diag-panel summary .section-title', { hasText: title }).first()

const PANES: DiagnosticsTabName[] = ['Setup', 'Packages and installs', 'Cloud models', 'On disk', 'In memory', 'Test models', 'Speaker detection',
  'Resources and ports', 'Feature use', 'Log', 'Reset library']

test('the panes are a list down the left; arrows, Home and End move between them; the choice survives a reload', async ({ page }) => {
  const unmocked = await guardWrites(page)
  await mockDiagnostics(page)
  await page.goto('/#/diagnostics')
  const list = page.getByRole('tablist', { name: 'Diagnostics' })
  await expect(list).toHaveAttribute('aria-orientation', 'vertical')
  await expect(list.getByRole('tab')).toHaveText(PANES)
  await expect(list.locator('.ui-tab-group')).toHaveText(['Install', 'Models', 'This PC'])
  await expect(diagTab(page, 'Setup')).toHaveAttribute('aria-selected', 'true')
  await diagTab(page, 'Setup').focus()
  await page.keyboard.press('ArrowDown')
  await expect(diagTab(page, 'Packages and installs')).toHaveAttribute('aria-selected', 'true')
  await expect(diagTab(page, 'Packages and installs')).toBeFocused()
  await page.keyboard.press('ArrowRight')
  await expect(diagTab(page, 'Cloud models')).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('End')
  await expect(diagTab(page, 'Reset library')).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('ArrowDown')
  await expect(diagTab(page, 'Setup')).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('ArrowUp')
  await expect(diagTab(page, 'Reset library')).toHaveAttribute('aria-selected', 'true')
  await diagTab(page, 'Resources and ports').click()
  await expect(heading(page, /^Ports/)).toBeVisible()
  await expect(heading(page, /^Setup/)).toBeHidden()
  await page.reload()
  await expect(diagTab(page, 'Resources and ports')).toHaveAttribute('aria-selected', 'true')
  expect(unmocked).toEqual([])
})

test('a link that names a card lands on its pane, scrolls to the card and focuses its heading', async ({ page }) => {
  await guardWrites(page)
  await mockDiagnostics(page)
  const cases: [string, DiagnosticsTabName, RegExp][] = [
    ['ports', 'Resources and ports', /^Ports/],
    ['log', 'Log', /^Log/],
    ['models', 'On disk', /^Models$/],
    ['test-models', 'Test models', /^Test my models/],
    ['speaker', 'Speaker detection', /^Speaker detection/],
    ['packages', 'Packages and installs', /^Packages/],
    ['setup', 'Setup', /^Setup/],
  ]
  for (const [card, pane, title] of cases) {
    await page.goto(`/#/diagnostics?card=${card}`)
    await expect(diagTab(page, pane), card).toHaveAttribute('aria-selected', 'true')
    await expect(heading(page, title), card).toBeInViewport()
    await expect(heading(page, title), card).toBeFocused()
  }
})

test('Reset library is the last item, set apart in red, and its pane holds only the reset', async ({ page }) => {
  await guardWrites(page)
  await mockDiagnostics(page)
  await page.goto('/#/diagnostics')
  const last = page.getByRole('tablist', { name: 'Diagnostics' }).getByRole('tab').last()
  await expect(last).toHaveText('Reset library')
  await expect(last).toHaveClass(/ui-tab-danger/)
  const resources = page.locator('.diag-panel:not([hidden]) .section-title')
  await diagTab(page, 'Resources and ports').click()
  await expect(resources).toHaveText([/^Resources/, /^Ports/])
  await expect(page.getByText('Danger zone')).toHaveCount(0)
  await page.goto('/#/diagnostics?card=reset')
  await expect(page.locator('.diag-panel:not([hidden]) .section-title')).toHaveText(['Reset library'])
})

test('a pane shows its sections in full: nothing to open', async ({ page }) => {
  await guardWrites(page)
  await mockDiagnostics(page)
  await page.goto('/#/diagnostics?tab=model-status')
  await expect(page.locator('.diag-panel:not([hidden]) details.section')).toHaveCount(0)
  await expect(heading(page, /^Cloud models/)).toBeVisible()
  await diagTab(page, 'Packages and installs').click()
  await expect(heading(page, /^Packages/)).toBeVisible()
})

test('Packages comes first and open, then the voice cloning engines under their own heading', async ({ page }) => {
  await guardWrites(page)
  await mockDiagnostics(page)
  await page.goto('/#/diagnostics?tab=packages')
  const packages = page.locator('.diag-panel:not([hidden]) details.section', { hasText: 'Packages' }).first()
  await expect(packages).toHaveAttribute('open', '')
  const engines = page.getByRole('heading', { name: 'Voice cloning engines' })
  await expect(engines).toBeVisible()
  const [pkgY, enginesY] = [(await packages.boundingBox())!.y, (await engines.boundingBox())!.y]
  expect(pkgY).toBeLessThan(enginesY)
})

test('Models on disk has no Benchmark Lab link (the menu has it) and Test models its own pane; the old places are gone', async ({ page }) => {
  await guardWrites(page)
  await mockDiagnostics(page)
  await enableDeveloperMode(page)
  await page.goto('/#/diagnostics?tab=models')
  await expect(page.getByRole('link', { name: 'Open Benchmark Lab' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Show model engines' })).toHaveCount(0)
  await expect(page.getByTestId('engines-moved')).toHaveCount(0)
  await expect(page.getByText('Test engines and prompts against golden sets.')).toHaveCount(0)
  await expect(page.getByText('Real-model check')).toHaveCount(0)
  await diagTab(page, 'Test models').click()
  await expect(heading(page, /^Test my models/)).toBeVisible()
  // The long notes sit behind the (i); the first sentence and the main button stay on the page.
  await expect(page.getByTestId('real-model-check').getByRole('button', { name: 'Help: Test my models' })).toBeVisible()
  await expect(page.getByText('Hugging Face offline mode')).toBeHidden()
  await page.getByRole('button', { name: 'Help: Test my models' }).click()
  await expect(page.getByText('Hugging Face offline mode')).toBeVisible()
})

test('panes show a badge for what needs attention', async ({ page }) => {
  await guardWrites(page)
  await mockDiagnostics(page, { ffmpegFound: false })
  await page.goto('/#/diagnostics')
  await expect(diagTab(page, 'Setup')).toContainText('1 to look at')
  await expect(diagTab(page, 'Resources and ports')).not.toContainText('to look at')
})

test('a link to a card works again after the pane was changed by hand', async ({ page }) => {
  await guardWrites(page)
  await mockDiagnostics(page)
  await page.goto('/#/diagnostics?card=ports')
  await expect(diagTab(page, 'Resources and ports')).toHaveAttribute('aria-selected', 'true')
  // Moving to another pane by hand and back by a link to the same address still works.
  await diagTab(page, 'Setup').click()
  await page.goto('/#/diagnostics?card=models')
  await expect(diagTab(page, 'On disk')).toHaveAttribute('aria-selected', 'true')
})

for (const style of ['frost', 'soft'] as const) {
  test(`with Larger text, ${style} Recommended installs fit beside the docked menu`, async ({ page }) => {
    await page.addInitScript((chosen) => {
      localStorage.setItem('baihe.navDock', 'docked')
      localStorage.setItem('baihe.textSize', 'larger')
      localStorage.setItem('baihe.style', chosen)
    }, style)
    await page.goto('/#/diagnostics')
    await expect(page.getByTestId('recommended-installs').getByRole('listitem').first()).toBeVisible()
    for (const width of [650, 700, 760, 910, 960, 1020]) {
      await page.setViewportSize({ width, height: 800 })
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth), { message: `${width}px` }).toBeLessThanOrEqual(0)
    }
  })
}
