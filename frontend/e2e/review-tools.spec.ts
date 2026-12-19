import { expect, test } from './fixtures'
import { openTab } from './reviewFolds'
import { clearDrama3Lines, clearLines, clearReviewResults, seedOneLine, seedReviewResults } from './reviewResultsSeed'

// The Review tools under the line list: one tab level of four groups (the shared
// Tabs), the last group remembered per title, a link opening a group, and each
// group about one desktop screen tall.

test.beforeEach(() => seedReviewResults())
test.afterAll(() => {
  clearReviewResults()
  clearLines(1)
})

const TABS = ['Look for problems', 'Change many lines', 'Records', 'Finish']
const tablist = (page: import('@playwright/test').Page) => page.getByRole('tablist', { name: 'Review tools' })

test('one tab level with the four groups; Look for problems lists the four checks, each with its Bulk switch', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/#/drama/3/review')
  await expect(tablist(page)).toBeVisible()
  await expect(page.getByRole('tablist', { name: 'Review tools' }).getByRole('tab')).toHaveCount(4)
  for (const name of TABS) await expect(tablist(page).getByRole('tab', { name: new RegExp(`^${name}`) })).toBeVisible()
  await expect(tablist(page).getByRole('tab', { name: /^Look for problems/ })).toHaveAttribute('aria-selected', 'true')

  const boxes = await page.getByTestId(/^review-job-/).evaluateAll((els) => els.map((e) => e.getBoundingClientRect()))
  expect(boxes).toHaveLength(4)
  expect(new Set(boxes.map((b) => Math.round(b.top))).size).toBe(4)
  expect(new Set(boxes.map((b) => Math.round(b.left))).size).toBe(1)
  for (const b of boxes) expect(b.height).toBeGreaterThanOrEqual(44)
  const row = page.getByTestId('review-job-consistency')
  await expect(row.getByRole('switch', { name: 'Bulk: Check consistency' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Help: Bulk', exact: true })).toBeVisible()
})

// The column is about 307px wide at 1280 and 381px from 1440; Larger text is the widest a label gets.
for (const [width, style, text] of [[1280, 'frost', 'default'], [1280, 'soft', 'default'], [1440, 'frost', 'default'], [1280, 'soft', 'larger']] as const) {
  test(`at ${width}px in ${style} with ${text} text the tabs keep one row and each check label one line`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/#/drama/3/review')
    await page.evaluate(([style, text]) => {
      if (style === 'soft') localStorage.setItem('baihe.style', style)
      if (text !== 'default') localStorage.setItem('baihe.textSize', text)
    }, [style, text])
    await page.reload()
    const tabs = tablist(page).getByRole('tab')
    await expect(tabs.first()).toHaveText(/^Look for problems.*Problems/)
    // Each one selected in turn: the selected tab is bold and so wider.
    for (let n = 0; n < 4; n++) {
      await tabs.nth(n).click()
      const boxes = await tabs.evaluateAll((els) => els.map((e) => e.getBoundingClientRect()))
      expect(new Set(boxes.map((b) => Math.round(b.top))).size, `one row with tab ${n + 1} selected`).toBe(1)
      for (const b of boxes) expect(b.height).toBeGreaterThanOrEqual(44)
    }
    await tabs.first().click()
    const lines = await page.getByTestId(/^review-job-/).getByRole('button').evaluateAll((els) =>
      els.map((e) => [e.textContent, e.scrollWidth <= e.clientWidth, e.getClientRects().length]))
    for (const [label, fits] of lines) expect(fits, `${label} fits on one line`).toBe(true)
  })
}

test('Change many lines opens one tool at a time, in order of use, and a link still opens its tool', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 })
  await page.goto('/#/drama/3/review?tools=change')
  const panel = page.locator('.review-toolbox-panel:not([hidden])')
  await expect(page.getByRole('group', { name: 'Fix flagged lines' })).toBeVisible()
  const tools = panel.locator('details.section:not(fieldset details.section):not(details.section details.section)')
  // Polled: the tools render as their data loads, Shorten overlong once the lines show the seeded line too long for its slot.
  const ORDER = ['Re-translate selected lines', 'Shorten overlong', 'Fix common errors', 'Merge short lines', 'Re-split long lines',
    'Re-time with Qwen3 aligner', 'Re-transcribe selected lines', 'Run 3 times, review differences', 'Structure']
  await expect.poll(() => tools.locator(':scope > summary .section-title').allTextContents()).toEqual(ORDER)
  for (const title of ORDER) {
    await tools.locator(':scope > summary', { hasText: title }).click()
    await expect(tools.and(page.locator('[open]'))).toHaveCount(1)
    await expect(tools.and(page.locator('[open]')).locator(':scope > summary .section-title')).toHaveText(title)
  }
  // The marker stays on the title's line: a long title wraps inside itself instead of onto a line of its own.
  const summary = tools.locator(':scope > summary', { hasText: 'Run 3 times' })
  const [title, row] = await Promise.all([summary.locator('.section-title').boundingBox(), summary.boundingBox()])
  expect(title!.x - row!.x).toBeGreaterThan(8)
})

// Below 1100px, where the tools sit under the lines in the page; beside them they scroll in their own column.
test('each group fits about one desktop screen, with no sideways scroll, light and dark', async ({ page }) => {
  await page.setViewportSize({ width: 1050, height: 800 })
  // Drawn at a 15px root; a panel is as tall as its text, so the one-screen allowance grows with the root size.
  const scale = (await page.evaluate(() => parseFloat(getComputedStyle(document.documentElement).fontSize))) / 15
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme })
    await page.goto('about:blank')
    await page.goto('/#/drama/3/review')
    await expect(tablist(page)).toBeVisible()
    for (const name of TABS) {
      await openTab(page, name)
      const panel = page.locator('.review-toolbox-panel:not([hidden])')
      expect((await panel.boundingBox())!.height, `${name} panel height`).toBeLessThanOrEqual(800 * scale)
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), `${name} sideways`).toBe(true)
    }
  }
})

test('the last group is remembered per title and a link opens a group', async ({ page }) => {
  await page.goto('/#/drama/3/review')
  await openTab(page, 'Records')
  await page.reload()
  await expect(tablist(page).getByRole('tab', { name: /^Records/ })).toHaveAttribute('aria-selected', 'true')
  // Another title has its own memory (the panel only shows on a title that has lines).
  seedOneLine(1)
  await page.goto('/#/drama/1/review')
  await expect(tablist(page).getByRole('tab', { name: /^Look for problems/ })).toHaveAttribute('aria-selected', 'true')
  // A link wins over the memory.
  await page.goto('/#/drama/3/review?tools=finish')
  await expect(tablist(page).getByRole('tab', { name: /^Finish/ })).toHaveAttribute('aria-selected', 'true')
})

test('a tab remembered or linked from before the grouping opens the group that holds its tools', async ({ page }) => {
  await page.goto('/#/drama/3/review')
  await expect(tablist(page)).toBeVisible()
  await page.evaluate(() => window.localStorage.setItem('baihe.pref.review.tools.tab.3', JSON.stringify('restructure')))
  await page.reload()
  await expect(tablist(page).getByRole('tab', { name: /^Change many lines/ })).toHaveAttribute('aria-selected', 'true')
  await expect(page.locator('.review-toolbox-panel:not([hidden])').locator('summary', { hasText: 'Structure' }).first()).toBeVisible()
  for (const [old, group, tool] of [['history', 'Records', 'Edit tendencies'], ['coverage', 'Look for problems', 'Coverage and pacing'], ['extras', 'Look for problems', 'Audio tags (SenseVoice)']]) {
    await page.goto('about:blank')
    await page.goto(`/#/drama/3/review?tools=${old}`)
    await expect(tablist(page).getByRole('tab', { name: new RegExp(`^${group}`) }), old).toHaveAttribute('aria-selected', 'true')
    await expect(page.locator('.review-toolbox-panel:not([hidden])').locator('summary', { hasText: tool }).first(), old).toBeVisible()
  }
})

test('Look for problems carries the Coverage count as coverage notes, explained by the counts help', async ({ page }) => {
  await page.goto('/#/drama/3/review')
  await expect(tablist(page).getByRole('tab', { name: /^Look for problems \d+ coverage notes?$/ })).toBeVisible()
  await expect(tablist(page).getByText(/coverage note/)).toHaveCount(1)
  // The help opens from the keyboard (no hover needed) and names every count on the screen.
  await page.getByRole('button', { name: 'Help: What the counts mean' }).focus()
  const help = page.getByRole('tooltip').filter({ hasText: 'Coverage notes:' })
  await expect(help).toBeVisible()
  for (const name of ['Flagged:', 'Not checked (', 'Coverage notes:']) await expect(help).toContainText(name)
  await page.keyboard.press('Escape')
  await expect(help).toBeHidden()
})

test('a group with nothing in it says so once', async ({ page }) => {
  clearDrama3Lines()
  // No lines, so the tools panel only shows when a link asks for it.
  await page.goto('/#/drama/3/review?tools=finish')
  await openTab(page, 'Finish')
  await expect(page.getByTestId('review-tab-empty')).toBeVisible()
  await expect(page.getByTestId('review-tab-empty')).toHaveCount(1)
})

test('the first card of a group is open the first time, the rest are closed, and a choice is remembered', async ({ page }) => {
  const card = (title: string) =>
    page.locator('details.section').filter({ has: page.locator(':scope > summary .section-title', { hasText: new RegExp(`^${title}$`) }) })
  await page.goto('/#/drama/3/review')
  await openTab(page, 'Finish')
  await expect(card('Burned subtitle preview')).toHaveAttribute('open', '')
  await expect(card('Mark episode reviewed')).not.toHaveAttribute('open', '')
  await card('Burned subtitle preview').locator(':scope > summary').click()
  // Section saves the choice from the <details> toggle event, which fires in a later task than the
  // click; reloading before it runs would lose the choice, so wait for the stored value.
  await page.waitForFunction(() => window.localStorage.getItem('baihe.section.review.aiExtras.burn') === '0')
  await page.reload()
  await openTab(page, 'Finish')
  await expect(card('Burned subtitle preview')).not.toHaveAttribute('open', '')
})

test('no group shows more than its first card open by default', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/#/drama/3/review')
  await expect(tablist(page)).toBeVisible()
  for (const name of TABS) {
    await openTab(page, name)
    const open = page.locator('.review-toolbox-panel:not([hidden]) details.section[open]:not(details.section details.section)')
    expect(await open.count(), `${name}: open cards`).toBeLessThanOrEqual(1)
  }
})

test('from 1100px the tools sit beside the lines in a column that scrolls on its own and the page does not scroll; below that they stay underneath', async ({ page }) => {
  for (const [width, height] of [[1440, 900], [1280, 720], [1100, 800]]) {
    await page.setViewportSize({ width, height })
    await page.goto('/#/drama/3/review')
    await expect(tablist(page)).toBeVisible()
    const lines = (await page.locator('.review-editor').boundingBox())!
    const tools = (await page.locator('.review-ai').boundingBox())!
    expect(tools.x, `beside at ${width}px`).toBeGreaterThanOrEqual(lines.x + lines.width)
    expect(await page.locator('.review-ai').evaluate((el) => getComputedStyle(el).overflowY)).toBe('auto')
    expect(await page.evaluate(() => document.documentElement.scrollHeight <= window.innerHeight + 1), `no page scroll at ${width}x${height}`).toBe(true)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    for (const name of TABS) {
      await openTab(page, name)
      expect(await page.locator('.review-ai').evaluate((el) => el.scrollWidth <= el.clientWidth + 1), `${name} fits the column at ${width}px`).toBe(true)
    }
  }

  await page.setViewportSize({ width: 1050, height: 800 })
  const lines2 = (await page.locator('.review-editor').boundingBox())!
  const tools2 = (await page.locator('.review-ai').boundingBox())!
  expect(tools2.y).toBeGreaterThanOrEqual(lines2.y + lines2.height - 1)
})
