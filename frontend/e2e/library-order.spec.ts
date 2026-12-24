import { expect, test } from './fixtures'
import { cardTitles, mockLibraryOrder } from './libraryOrderMocks'
import { openLibraryView, setLibraryView } from './mockHelpers'

test.beforeEach(async ({ page }) => {
  await mockLibraryOrder(page)
  await page.goto('/')
  await expect(page.getByTestId('drama-count')).toHaveText('5 titles')
})

test('sorts by stream / release date, undated last, and remembers the choice', async ({ page }) => {
  expect(await cardTitles(page)).toEqual(['Zeta', 'Mid', 'Early', 'Loose', 'Solo'])
  await setLibraryView(page, { sort: 'date-asc' })
  expect(await cardTitles(page)).toEqual(['Solo', 'Early', 'Mid', 'Zeta', 'Loose'])
  await expect(page.getByTestId('card-release-date').first()).toHaveText('2022-12-31')
  await setLibraryView(page, { sort: 'date-desc' })
  expect(await cardTitles(page)).toEqual(['Zeta', 'Mid', 'Early', 'Solo', 'Loose'])
  await page.reload()
  await expect(page.getByTestId('drama-count')).toHaveText('5 titles')
  expect(await cardTitles(page)).toEqual(['Zeta', 'Mid', 'Early', 'Solo', 'Loose'])
  await expect((await openLibraryView(page)).getByLabel('Sort by')).toHaveValue('date-desc')
})

for (const dock of ['float', 'docked']) {
  test(`at 1280x800 the toolbar is one row with the side menu ${dock}, in select mode too`, async ({ page }) => {
    await page.addInitScript((d) => localStorage.setItem('baihe.navDock', d), dock)
    await page.setViewportSize({ width: 1280, height: 800 })
    await page.reload()
    await expect(page.getByTestId('drama-count')).toHaveText('5 titles')
    const oneRow = async () => {
      const middles = await page.locator('.library-toolbar .toolbar-row > *').evaluateAll((els) =>
        els.map((e) => e.getBoundingClientRect()).map((r) => r.top + r.height / 2))
      expect(middles.length).toBeGreaterThanOrEqual(5)
      expect(Math.max(...middles) - Math.min(...middles)).toBeLessThanOrEqual(2)
    }
    await oneRow()
    await page.getByRole('button', { name: 'Select', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Done selecting' })).toBeVisible()
    await oneRow()
  })
}

test('View opens from the keyboard; Escape goes back to its button and a click elsewhere closes it', async ({ page }) => {
  const button = page.locator('.toolbar-menu > summary', { hasText: 'View' })
  const view = page.getByRole('group', { name: 'View', exact: true })
  await button.focus()
  await page.keyboard.press('Enter')
  await expect(view).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(view).toBeHidden()
  await expect(button).toBeFocused()
  await button.click()
  await expect(view).toBeVisible()
  await page.getByTestId('drama-count').click()
  await expect(view).toBeHidden()
})

test('beside the count, the sorting and grouping are named unless both are the usual ones', async ({ page }) => {
  const summary = page.getByTestId('view-summary')
  await expect(summary).toHaveCount(0)
  await setLibraryView(page, { sort: 'title', group: 'Series' })
  await expect(summary).toHaveText('Sorted: Title (A-Z) · Grouped: Series')
  await page.reload()
  await expect(summary).toHaveText('Sorted: Title (A-Z) · Grouped: Series')
  await setLibraryView(page, { sort: 'added', group: 'None' })
  await expect(summary).toHaveCount(0)
})

test('List view shows the date as a column', async ({ page }) => {
  await setLibraryView(page, { layout: 'List' })
  await expect(page.getByRole('columnheader', { name: 'Released' })).toBeVisible()
  await expect(page.getByRole('row', { name: /Solo/ })).toContainText('2022-12-31')
})

test('groups by series: oldest first inside, No series last, collapse is remembered', async ({ page }) => {
  await setLibraryView(page, { group: 'Series' })
  const groups = page.getByTestId('title-group')
  await expect(groups).toHaveCount(3)
  await expect(groups.nth(0).locator('.title-group-name')).toHaveText('Alpha')
  await expect(groups.nth(1).locator('.title-group-name')).toHaveText('Saga')
  await expect(groups.nth(1)).toContainText('2 titles · Anime ×1 · Manga ×1')
  await expect(groups.nth(2).locator('.title-group-name')).toHaveText('No series')
  // Oldest first by date inside a series ("watch in order"); the undated title is last in No series.
  expect(await groups.nth(1).locator('.drama-card-title').allTextContents()).toEqual(['Mid', 'Zeta'])
  expect(await groups.nth(2).locator('.drama-card-title').allTextContents()).toEqual(['Solo', 'Loose'])

  await groups.nth(1).getByRole('button', { name: /Saga/ }).click()
  await expect(groups.nth(1).locator('.drama-card-title')).toHaveCount(0)
  await page.reload()
  await expect((await openLibraryView(page)).getByRole('radio', { name: 'Series' })).toBeChecked()
  await expect(page.getByTestId('title-group').nth(1).locator('.drama-card-title')).toHaveCount(0)
  await expect(page.getByTestId('title-group').nth(0).locator('.drama-card-title')).toHaveCount(1)
})

test('search applies inside groups and an empty group disappears', async ({ page }) => {
  await setLibraryView(page, { group: 'Series' })
  await page.getByLabel('Search titles, people, tags and series').fill('zeta')
  await expect(page.getByTestId('drama-count')).toHaveText('1 title')
  const groups = page.getByTestId('title-group')
  await expect(groups).toHaveCount(1)
  await expect(groups.first().locator('.title-group-name')).toHaveText('Saga')
  await expect(page.getByRole('link', { name: 'Open series Saga' })).toHaveAttribute('href', '#/series/7')
  await expect(page.getByRole('link', { name: 'Rename series Saga' })).toHaveAttribute('href', '#/series/7?tab=settings')
  await expect(page.getByRole('link', { name: 'Delete series Saga' })).toHaveAttribute('href', '#/series/7?tab=settings')
})

test('groups by media type and by status', async ({ page }) => {
  await setLibraryView(page, { group: 'Media type' })
  await expect(page.getByTestId('title-group').locator('.title-group-name')).toHaveText(['Anime', 'Manga', 'Novel'])
  await setLibraryView(page, { group: 'Status' })
  await expect(page.getByTestId('title-group')).toHaveCount(1)
})

test('select all in a grouped Library never takes titles hidden in a collapsed group', async ({ page }) => {
  await setLibraryView(page, { group: 'Series' })
  const groups = page.getByTestId('title-group')
  await expect(groups).toHaveCount(3)
  await groups.nth(1).getByRole('button', { name: /Saga/ }).click()
  await page.getByRole('button', { name: 'Select', exact: true }).click()
  await page.getByRole('button', { name: 'Select all', exact: true }).click()
  const bar = page.getByRole('region', { name: 'Selection' })
  // Alpha (1) + No series (2); Saga's two titles are collapsed away.
  await expect(bar.getByTestId('selected-count')).toHaveText('3 selected')
  await bar.getByRole('button', { name: 'Delete…' }).click()
  await expect(bar).toContainText('Delete 3 titles with lines and files. Can’t be undone.')
  await expect(bar.getByRole('button', { name: 'Delete 3' })).toBeVisible()
})

test('a group header selects only its own rows, and collapsing drops its titles from the selection', async ({ page }) => {
  await setLibraryView(page, { group: 'Series' })
  await page.getByRole('button', { name: 'Select', exact: true }).click()
  await page.getByRole('checkbox', { name: 'Select all in Saga' }).check()
  const bar = page.getByRole('region', { name: 'Selection' })
  await expect(bar.getByTestId('selected-count')).toHaveText('2 selected')
  await page.getByTestId('title-group').nth(1).getByRole('button', { name: /Saga/ }).click()
  await expect(page.getByTestId('selected-count')).toHaveText('0 selected')
})

test('when the series list fails, grouping by series falls back to the plain list with a Retry', async ({ page }) => {
  let fail = true
  await page.route('**/api/series', (r) =>
    fail ? r.fulfill({ status: 500, json: { error: { code: 'x', message: 'down' } } }) : r.fallback())
  await page.reload()
  await expect(page.getByTestId('drama-count')).toHaveText('5 titles')
  const view = await openLibraryView(page)
  await view.getByRole('radio', { name: 'Series' }).click()
  await expect(page.getByTestId('series-load-failed')).toContainText('Series could not be loaded; showing the plain list.')
  await expect(view.getByRole('radio', { name: 'None' })).toBeChecked()
  await expect(page.getByTestId('view-summary')).toHaveCount(0)
  await expect(page.getByTestId('title-group')).toHaveCount(0)
  await page.keyboard.press('Escape')
  fail = false
  await page.getByRole('button', { name: 'Retry' }).click()
  await expect(page.getByTestId('title-group')).toHaveCount(3)
  await expect((await openLibraryView(page)).getByRole('radio', { name: 'Series' })).toBeChecked()
  await expect(page.getByTestId('series-load-failed')).toHaveCount(0)
})
