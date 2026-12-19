import AxeBuilder from '@axe-core/playwright'
import type { Page } from '@playwright/test'

import { expect, test } from './fixtures'
import { guardWrites } from './mockHelpers'

// The active line's toolbar and its More menu on a wide screen: five controls on the row, every other action in a
// menu under the button, reached by pointer and by keyboard alone. Lines are mocked, so nothing is written.

const line = (id: number) => ({
  id, idx: id - 1, start: id * 2, end: id * 2 + 1.5, zh: `第${id}句`, en: `Line ${id}`, speaker: null,
  speaker_manual: false, sfx: false, flag: id === 2 ? 'uncertain' : null, flag_note: id === 2 ? 'check' : null,
  dub_filename: null, lang: null, confidence: null, reviewed: false, mark: null,
})

async function open(page: Page, width = 1280) {
  await page.setViewportSize({ width, height: 900 })
  const lines = [1, 2, 3, 4].map(line)
  await guardWrites(page)
  await page.route('**/api/review/dramas/3/lines?*', (route) =>
    route.fulfill({ json: { lines, page: 1, page_size: 40, total: lines.length, flagged_count: 1, untranslated_count: 0 } }))
  await page.goto('/#/drama/3/review')
  await expect(page.locator('.review-line:not(.review-skeleton)')).toHaveCount(4)
  const row = page.locator('.review-line[data-line-id="2"]')
  await row.locator('.review-idx').click()
  await expect(row).toHaveAttribute('aria-current', 'true')
  return row
}

const menu = (page: Page) => page.getByRole('menu', { name: 'Line #2' })

test('the toolbar keeps five controls with their keys shown; More opens a menu under itself, not a dialog', async ({ page }) => {
  const row = await open(page)
  const bar = row.getByRole('toolbar')
  // This title has no audio, so no Play.
  await expect(bar.getByRole('button')).toHaveText(['Edit details', 'Re-write', 'Mark checked', 'More'])
  // A fine pointer shows each key inside its button.
  const hint = bar.getByRole('button', { name: 'Edit details' }).locator('.key-hint')
  await expect(hint).toBeVisible()
  expect(await hint.evaluate((el) => getComputedStyle(el, '::after').content)).toBe('"D"')

  const more = bar.getByRole('button', { name: 'More actions for line 2' })
  await expect(more).toHaveAttribute('aria-haspopup', 'menu')
  await more.click()
  await expect(menu(page)).toBeVisible()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(more).toHaveAttribute('aria-expanded', 'true')
  const [b, m] = await Promise.all([more.boundingBox(), menu(page).boundingBox()])
  // Hung under the button, the page scrolled to make room for it, so it never covers the row's own text.
  expect(m!.y).toBeGreaterThanOrEqual(b!.y + b!.height)
  await expect(menu(page).getByRole('group')).toHaveCount(4)
  for (const group of ['Fix', 'Structure', 'Mark', 'Advanced']) await expect(menu(page).getByRole('group', { name: group })).toBeVisible()
  for (const name of ['Why this? (AI)', 'Split line…', 'Merge with next…', 'Mark wrong', 'Mark mixed', 'Dismiss flag']) {
    await expect(menu(page).getByRole('menuitem', { name })).toBeVisible()
  }
  // Delete comes last, after a separator.
  await expect(menu(page).getByRole('menuitem').last()).toHaveText('Delete line…')
  await expect(menu(page).getByRole('menuitem', { name: 'Merge with next…' })).toHaveAttribute('aria-keyshortcuts', 'M')
  if (process.env.SHOT_DIR) {
    await page.screenshot({ path: `${process.env.SHOT_DIR}/line-menu-1280.png` })
    await page.setViewportSize({ width: 1920, height: 1080 })
    await page.screenshot({ path: `${process.env.SHOT_DIR}/line-menu-1920.png` })
  }

  // A click on the button again closes it.
  await more.click()
  await expect(menu(page)).toHaveCount(0)
  await expect(more).toHaveAttribute('aria-expanded', 'false')
})

test('by keyboard alone: O opens it, arrows and a letter move, Enter runs an item, Esc returns to More', async ({ page }) => {
  const row = await open(page)
  await page.route('**/api/line-ai/dramas/3/lines/*/explain', (route) =>
    route.fulfill({ json: { line_id: 2, explanation: 'Plain.', engine: 'x', model: null } }))
  const more = row.getByRole('button', { name: 'More actions for line 2' })
  await row.focus()
  await page.keyboard.press('o')
  const items = menu(page).getByRole('menuitem')
  await expect(items.first()).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await expect(items.nth(1)).toBeFocused()
  await page.keyboard.press('ArrowUp')
  await page.keyboard.press('ArrowUp')
  await expect(items.last()).toBeFocused()
  await page.keyboard.press('Home')
  await expect(items.first()).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(menu(page)).toHaveCount(0)
  await expect(more).toBeFocused()

  // Enter on the focused More opens it again; W jumps to Why this?, and Enter runs it.
  await page.keyboard.press('Enter')
  await expect(items.first()).toBeFocused()
  await page.keyboard.press('w')
  await expect(menu(page).getByRole('menuitem', { name: 'Why this? (AI)' })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(menu(page)).toHaveCount(0)
  await expect(row.getByTestId('line-ai-explanation')).toHaveText('Plain.')

  // A form still opens in the sheet.
  await more.focus()
  await page.keyboard.press('Enter')
  await page.keyboard.press('s')
  await expect(menu(page).getByRole('menuitem', { name: 'Split line…' })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('dialog', { name: 'Split line #2' })).toBeVisible()
})

test('Delete keeps its two steps in the menu, and Shift+Delete opens it armed', async ({ page }) => {
  const row = await open(page)
  await row.getByRole('button', { name: 'More actions for line 2' }).click()
  const del = menu(page).getByRole('menuitem', { name: 'Delete line…' })
  await del.click()
  await expect(menu(page).getByRole('menuitem', { name: 'Confirm delete #2' })).toBeFocused()
  await page.keyboard.press('Escape')
  await row.focus()
  await page.keyboard.press('Shift+Delete')
  await expect(menu(page).getByRole('menuitem', { name: 'Confirm delete #2' })).toBeFocused()
})

for (const style of ['frost', 'soft'] as const) {
  for (const theme of ['light', 'dark'] as const) {
    test(`axe finds nothing on the row and its menu in ${style} ${theme}`, async ({ page }) => {
      const row = await open(page)
      await page.evaluate(([s, t]) => {
        if (s === 'soft') document.documentElement.setAttribute('data-style', s)
        document.documentElement.setAttribute('data-theme', t)
      }, [style, theme])
      await row.getByRole('button', { name: 'More actions for line 2' }).click()
      await expect(menu(page)).toBeVisible()
      const { violations } = await new AxeBuilder({ page }).include('.review-line.is-active').include('.popmenu')
        .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']).analyze()
      expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`)).toEqual([])
    })
  }
}
