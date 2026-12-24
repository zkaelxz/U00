import { expect, test, type Locator, type Page } from '@playwright/test'

import { openLibraryView, setLibraryView } from './mockHelpers'
import { placeholderSpare } from './placeholderFits'

// Data comes from e2e/serve_seeded_api.py -- three dramas.

// The Library's drama list, so the Continue shelf and Library tools never match.
const dramas = (page: Page) => page.getByRole('region', { name: 'Titles' })

test('shows the library from the real API', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('drama-count')).toHaveText('3 titles')
  // A reachable server shows no status badge.
  await expect(page.getByTestId('api-status')).toHaveCount(0)
  await expect(dramas(page).getByRole('link', { name: 'Signal', exact: true })).toBeVisible()
  // Humanized badges, no raw codes.
  const card = page.locator('.drama-card', { hasText: 'Signal' })
  await expect(card).toContainText('Not started')
  await expect(card).toContainText('Korean')
  await expect(card).toContainText('Video drama')
})

test('the "Can\'t reach Baihe" badge comes and goes with the server', async ({ page }) => {
  await page.route('**/api/meta', (route) => route.abort())
  await page.goto('/')
  await expect(page.getByTestId('api-status')).toBeVisible()
  // Checked again when the window comes back to the front (and every 30 s).
  await page.unroute('**/api/meta')
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(page.getByTestId('api-status')).toHaveCount(0)
})

test('filters go through the API', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('drama-count')).toHaveText('3 titles')

  await page.getByRole('button', { name: 'Favorite' }).click()
  await expect(page.getByTestId('drama-count')).toHaveText('1 title')
  await expect(
    dramas(page).getByRole('link', { name: 'Grandmaster of Demonic Cultivation', exact: true }),
  ).toBeVisible()

  await page.getByRole('button', { name: 'All titles' }).click()
  await page.getByLabel('Search titles, people, tags and series').fill('Heaven')
  await expect(page.getByTestId('drama-count')).toHaveText('1 title')

  await page.getByLabel('Search titles, people, tags and series').fill('zzz-nothing')
  await expect(page.getByText('No titles match.')).toBeVisible()
  await page.getByRole('button', { name: 'Clear filters' }).click()
  await expect(page.getByTestId('drama-count')).toHaveText('3 titles')
})

test('Details opens a sheet; Esc closes it and returns focus', async ({ page }) => {
  await page.goto('/')
  const details = dramas(page).getByRole('button', { name: 'Details: Grandmaster of Demonic Cultivation' })
  await details.click()
  const sheet = page.getByRole('dialog', { name: 'Grandmaster of Demonic Cultivation' })
  await expect(sheet).toContainText('Seeded for the e2e test.')
  await expect(sheet).toContainText('墨香铜臭 (Mo Xiang Tong Xiu)')
  await expect(sheet).toContainText('Audio drama')
  await expect(sheet.getByRole('link', { name: 'Open workspace' })).toHaveClass(/btn-primary/)
  // An audio drama: Listen, opening the Watch page.
  await expect(sheet.getByRole('link', { name: 'Listen', exact: true })).toHaveAttribute('href', /#\/watch\/\d+$/)
  await page.keyboard.press('Escape')
  await expect(sheet).toBeHidden()
  await expect(details).toBeFocused()
})

test('covers view shows a cover per title; the choice is remembered', async ({ page }) => {
  await page.goto('/')
  await setLibraryView(page, { layout: 'Covers' })
  await expect(page.locator('.cover-grid .cover-cell')).toHaveCount(3)
  await expect(page.locator('.drama-grid')).toHaveCount(0)
  await page.getByRole('button', { name: 'Details: Signal' }).click()
  await expect(page.getByRole('dialog', { name: 'Signal' })).toBeVisible()
  await page.keyboard.press('Escape')
  await page.reload()
  await expect((await openLibraryView(page)).getByRole('radio', { name: 'Covers' })).toBeChecked()
  await expect(page.locator('.cover-grid .cover-cell')).toHaveCount(3)
})

test('grid and list views; the choice is remembered', async ({ page }) => {
  await page.goto('/')
  await expect(page.locator('.drama-grid .drama-card')).toHaveCount(3)
  await setLibraryView(page, { layout: 'List' })
  await expect(dramas(page).getByRole('row')).toHaveCount(4) // header + 3 dramas
  const row = dramas(page).getByRole('row').filter({ hasText: 'Signal' })
  await expect(row.getByRole('link', { name: 'Signal', exact: true })).toHaveAttribute('href', /#\/drama\/\d+$/)
  await expect(row).toContainText('Korean')
  await row.getByRole('button', { name: 'Details: Signal' }).click()
  await expect(page.getByRole('dialog', { name: 'Signal' })).toBeVisible()
  await page.keyboard.press('Escape')
  await page.reload()
  await expect((await openLibraryView(page)).getByRole('radio', { name: 'List' })).toBeChecked()
  await expect(page.locator('.drama-grid')).toHaveCount(0)
})

test('the card title opens the workspace in one click', async ({ page }) => {
  await page.goto('/')
  await dramas(page).getByRole('link', { name: 'Signal', exact: true }).click()
  await expect(page).toHaveURL(/#\/drama\/\d+$/)
  // The seeded drama has no lines, so its current stage is Source.
  await expect(page.getByRole('link', { name: 'Transcribe', exact: true })).toHaveAttribute('aria-current', 'page')
})

test('beside the docked menu the search box shows its whole placeholder, wrapping the toolbar instead', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('baihe.navDock', 'docked'))
  await page.goto('/')
  const search = page.getByRole('searchbox', { name: /Search titles/ })
  await expect(search).toBeVisible()
  // These widths each cut the placeholder when the box started at 16rem.
  for (const width of [700, 850, 1280]) {
    await page.setViewportSize({ width, height: 720 })
    const spare = await placeholderSpare(search)
    expect(spare, `${width}px`).toBeGreaterThanOrEqual(0)
  }
})

for (const style of ['frost', 'soft'] as const) {
  test(`with Larger text, a ${style} window just wider than a phone cuts no search hint and does not scroll sideways`, async ({ page }) => {
    await page.addInitScript((chosen) => {
      localStorage.setItem('baihe.navDock', 'docked')
      localStorage.setItem('baihe.textSize', 'larger')
      localStorage.setItem('baihe.style', chosen)
    }, style)
    await page.goto('/')
    const fits = async (search: Locator) => {
      for (const width of [640, 660, 680]) {
        await page.setViewportSize({ width, height: 720 })
        expect(await placeholderSpare(search), `${width}px`).toBeGreaterThanOrEqual(0)
        expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth), `${width}px`).toBeLessThanOrEqual(0)
      }
    }
    const titles = page.getByRole('searchbox', { name: 'Search titles, people, tags and series' })
    await expect(titles).toBeVisible()
    await fits(titles)
    await page.getByRole('radio', { name: 'Lines' }).check({ force: true })
    await fits(page.getByRole('searchbox', { name: 'Search all lines' }))
  })
}
