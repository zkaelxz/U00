import type { Page } from '@playwright/test'

import { expect, test } from './fixtures'
import { openFoldFor, openTab } from './reviewFolds'
import { clearDrama3Lines, python } from './reviewResultsSeed'
import { openReviewMore } from './reviewToolbar'

// Find and replace over a title's lines, against the real seeded API (drama 3): its button beside the search box, H, its
// card among the tools, the searched words it starts with, and where the focus goes. What Apply does with a stale or a
// very long list is in review-stage.spec.ts.

function seed(translations: string[]) {
  python(`
from core import Line
db.update_drama(3, audio_filename=None, source_video_filename=None)
db.save_lines(3, [Line(idx=i, start=i * 2.0, end=i * 2.0 + 1.5, zh=f'第{i}句', en=en) for i, en in enumerate(${JSON.stringify(translations)})])
`)
}

test.afterAll(() => clearDrama3Lines())

const rows = (page: Page) => page.locator('.review-line:not(.review-skeleton)')
const button = (page: Page) => page.getByRole('button', { name: 'Find and replace', exact: true })
const panelOf = (page: Page) => page.getByRole('region', { name: 'Find and replace' })

async function open(page: Page, count: number) {
  await page.goto('/#/drama/3/review')
  await expect(rows(page)).toHaveCount(count)
}

test('H carries the searched words into Find, Apply changes the lines, and closing goes back to the button', async ({ page }) => {
  seed(['Mira looked back.', 'The rain stopped.', 'Wait for me, Mira!'])
  await open(page, 3)
  const search = page.getByLabel('Search lines')
  // In the box, H is a letter.
  await search.pressSequentially('hush')
  await expect(search).toHaveValue('hush')
  await expect(panelOf(page)).toHaveCount(0)

  await search.fill('Mira')
  await expect(page.getByTestId('search-count')).toHaveText('2 matches')
  await page.keyboard.press('Tab')
  await page.keyboard.press('h')
  const panel = panelOf(page)
  await expect(panel.getByLabel('Find', { exact: true })).toHaveValue('Mira')
  await expect(panel.getByLabel('Replace with')).toBeFocused()
  await expect(button(page)).toHaveAttribute('aria-expanded', 'true')

  await page.keyboard.type('Nora')
  await panel.getByRole('button', { name: 'Preview' }).click()
  await expect(panel.getByTestId('fr-matches').locator('li')).toHaveCount(2)
  await panel.getByRole('button', { name: 'Apply 2 changes' }).click()
  await expect(panel.getByTestId('fr-result')).toContainText('Applied 2; skipped 0')
  await page.getByRole('button', { name: 'Clear search' }).click()
  await expect(rows(page).getByTestId('line-en')).toHaveText(['Nora looked back.', 'The rain stopped.', 'Wait for me, Nora!'])

  await panel.getByRole('button', { name: 'Close' }).click()
  await expect(panel).toHaveCount(0)
  await expect(button(page)).toBeFocused()
  await expect(button(page)).toHaveAttribute('aria-expanded', 'false')
})

test('Preview shows a match inside a longer word, Whole words leaves it out, and Line history holds the lines from before', async ({ page }) => {
  seed(['The other one said he would.', 'Is he here?'])
  await open(page, 2)
  await button(page).click()
  const panel = panelOf(page)
  await panel.getByLabel('Find', { exact: true }).fill('he')
  await panel.getByLabel('Replace with').fill('she')
  await panel.getByRole('button', { name: 'Preview' }).click()
  const after = panel.getByTestId('fr-matches').locator('ins')
  await expect(after).toHaveText(['Tshe otsher one said she would.', 'Is she shere?'])
  // The list was made without it, so it goes: Apply can only take what a new Preview shows.
  await panel.getByRole('switch', { name: 'Whole words' }).click()
  await expect(panel.getByRole('button', { name: 'Apply 0 changes' })).toBeDisabled()
  await panel.getByRole('button', { name: 'Preview' }).click()
  await expect(after).toHaveText(['The other one said she would.', 'Is she here?'])
  await panel.getByRole('button', { name: 'Apply 2 changes' }).click()
  await expect(rows(page).getByTestId('line-en')).toHaveText(['The other one said she would.', 'Is she here?'])

  await openFoldFor(page, 'Records')
  await page.getByTestId('history-list').getByRole('button', { name: /^Restore version: before find and replace/ }).first().click()
  await page.getByLabel('Type restore to confirm').fill('restore')
  await page.getByRole('button', { name: 'Restore snapshot' }).click()
  await expect(rows(page).getByTestId('line-en')).toHaveText(['The other one said he would.', 'Is he here?'])
})

test('the button opens it with the cursor in Find, says what Preview needs, and leaves the lines on the screen', async ({ page }) => {
  seed(['Mira looked back.', 'The rain stopped.', 'Wait for me, Mira!'])
  await page.setViewportSize({ width: 1280, height: 800 })
  await open(page, 3)
  await button(page).click()
  const panel = panelOf(page)
  const find = panel.getByLabel('Find', { exact: true })
  await expect(find).toBeFocused()
  const preview = panel.getByRole('button', { name: 'Preview' })
  await expect(preview).toBeDisabled()
  await expect(preview).toHaveAccessibleDescription('Still needed: text to find.')
  await expect(panel.getByText('Still needed: text to find.')).toBeVisible()
  for (const width of [1280, 900]) {
    await page.setViewportSize({ width, height: 800 })
    expect((await panel.boundingBox())!.height, `the panel's height at ${width}px`).toBeLessThanOrEqual(200)
  }
  await find.fill('x')
  await expect(preview).toBeEnabled()
  await expect(panel.getByText('Still needed: text to find.')).toHaveCount(0)
  await button(page).click()
  await expect(panel).toHaveCount(0)
})

test('left open, it comes back without taking the focus from the lines, and H goes to it', async ({ page }) => {
  seed(['Mira looked back.', 'The rain stopped.', 'Wait for me, Mira!'])
  await open(page, 3)
  await button(page).click()
  await page.reload()
  const panel = panelOf(page)
  await expect(panel).toBeVisible()
  await expect(rows(page)).toHaveCount(3)
  await page.keyboard.press('j')
  await expect(rows(page).nth(1)).toBeFocused()
  await page.keyboard.press('h')
  await expect(panel.getByLabel('Find', { exact: true })).toBeFocused()
  await expect(panel.getByLabel('Find', { exact: true })).toHaveValue('')
})

test('its card among the tools opens it and scrolls to it from far down the lines', async ({ page }) => {
  seed(Array.from({ length: 40 }, (_, i) => `Line ${i}`))
  for (const width of [1280, 1050]) {
    await page.setViewportSize({ width, height: 800 })
    await page.goto('about:blank')
    await open(page, 40)
    await openTab(page, 'Change many lines')
    const card = page.getByRole('group', { name: 'Find and replace' })
    await expect(card).toContainText('Change a word or phrase in every translation at once.')
    await rows(page).last().scrollIntoViewIfNeeded()
    await card.getByRole('button', { name: 'Open Find and replace' }).click()
    const panel = panelOf(page)
    await expect(panel.getByLabel('Find', { exact: true })).toBeFocused()
    await expect(panel).toBeInViewport({ ratio: 1 })
    const bar = (await page.locator('.review-toolbar').boundingBox())!
    expect((await panel.boundingBox())!.y, `clear of the toolbar at ${width}px`).toBeGreaterThanOrEqual(bar.y + bar.height)
    await panel.getByRole('button', { name: 'Close' }).click()
  }
})

// The side menu takes 15rem and the tools their column, so these leave the row about 670 and 490px.
test('a long search keeps the toolbar in one row beside a docked menu, and Find and replace is under More where the row is too narrow', async ({ page }) => {
  seed(Array.from({ length: 220 }, (_, i) => `Line ${i}: Mira looked back.`))
  await page.addInitScript(() => localStorage.setItem('baihe.navDock', 'docked'))
  const fits = async (width: number) => {
    const row = (await page.locator('.review-row-a').boundingBox())!
    const more = (await page.locator('.review-more-menu').boundingBox())!
    expect(more.x + more.width, `More is inside the row at ${width}px`).toBeLessThanOrEqual(row.x + row.width + 1)
  }
  await page.setViewportSize({ width: 1280, height: 800 })
  await open(page, 40)
  await expect(button(page)).toHaveText('Replace')
  await fits(1280)
  await page.getByLabel('Search lines').fill('Mira')
  await expect(page.getByTestId('search-count')).toHaveText('First 200 matches shown; there may be more.')
  await expect(button(page)).toHaveText('Find and replace')
  await fits(1280)
  expect((await page.getByLabel('Search lines').boundingBox())!.width, 'the searched words show').toBeGreaterThan(100)

  await page.setViewportSize({ width: 1100, height: 800 })
  await page.getByRole('button', { name: 'Clear search' }).click()
  await expect(button(page)).toHaveCount(0)
  await fits(1100)
  await (await openReviewMore(page)).getByRole('button', { name: 'Find and replace…' }).click()
  await expect(panelOf(page).getByLabel('Find', { exact: true })).toBeFocused()
  await panelOf(page).getByRole('button', { name: 'Close' }).click()
  await expect(page.locator('.review-more-menu > summary')).toBeFocused()
})
