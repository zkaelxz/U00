import { expect, test, type Page } from '@playwright/test'

import { openLibraryFilters } from './mockHelpers'
import { navLink, openMenu } from './settingsNav'

// Library parity (inventory L02, L07, L15). Filters run against the real
// seeded API (e2e/serve_seeded_api.py: three dramas); the Continue shelf and
// the history clear are mocked so the shared library is left as it was.

// The Library's own drama list, so a link or button elsewhere on the page
// (Continue shelf, Library tools) never matches.
const dramas = (page: Page) => page.getByRole('region', { name: 'Titles' })
const tools = (page: Page) => page.getByRole('region', { name: 'Library tools' })

test('Filters: language, studio, author, voice actor and custom tags go through the API', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('drama-count')).toHaveText('3 titles')
  const more = await openLibraryFilters(page)

  await more.getByLabel('Language', { exact: true }).selectOption('ko')
  await expect(page.getByTestId('drama-count')).toHaveText('1 title')
  await expect(dramas(page).getByRole('link', { name: 'Signal', exact: true })).toBeVisible()
  await expect(page.locator('.filters-menu > summary')).toHaveText('Filters (1)')
  await page.getByRole('button', { name: 'Clear these filters' }).click()
  await expect(page.getByTestId('drama-count')).toHaveText('3 titles')

  await expect(more.getByLabel('Studio', { exact: true })).toBeVisible()
  await expect(more.getByLabel('Voice actor', { exact: true })).toBeVisible()
  await expect(more.getByLabel('Author', { exact: true }).locator('option', { hasText: '墨香铜臭' })).toHaveCount(1)
  await more.getByLabel('Author', { exact: true }).selectOption('墨香铜臭')
  await expect(page.getByTestId('drama-count')).toHaveText('1 title')
  await more.getByLabel('Author', { exact: true }).selectOption('')

  await page.getByRole('checkbox', { name: 'wuxia' }).check()
  await expect(page.getByTestId('drama-count')).toHaveText('1 title')
  await expect(dramas(page).getByRole('link', { name: 'Grandmaster of Demonic Cultivation', exact: true })).toBeVisible()
  await page.getByRole('checkbox', { name: 'wuxia' }).uncheck()
  await expect(page.getByTestId('drama-count')).toHaveText('3 titles')
})

test('Filters: Reading state goes through the API', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('drama-count')).toHaveText('3 titles')
  const more = await openLibraryFilters(page)
  await more.getByLabel('Reading state', { exact: true }).selectOption('not_started')
  await expect(page.locator('.filters-menu > summary')).toHaveText('Filters (1)')
  await expect(page.getByTestId('drama-count')).toHaveText('3 titles')
  const sent = page.waitForRequest((r) => r.url().includes('/api/library/dramas') && r.url().includes('reading_state=finished'))
  await more.getByLabel('Reading state', { exact: true }).selectOption('finished')
  await sent
  await expect(page.getByText('No titles match.')).toBeVisible()
})

test('a Filters choice with no match: Clear filters resets it too', async ({ page }) => {
  await page.goto('/')
  const more = await openLibraryFilters(page)
  await page.getByRole('checkbox', { name: 'wuxia' }).check()
  await more.getByLabel('Language', { exact: true }).selectOption('ko')
  await expect(page.getByText('No titles match.')).toBeVisible()
  await page.getByRole('button', { name: 'Clear filters', exact: true }).click()
  await expect(page.getByTestId('drama-count')).toHaveText('3 titles')
  await expect(page.locator('.filters-menu > summary')).toHaveText('Filters')
  await expect((await openLibraryFilters(page)).getByRole('checkbox', { name: 'wuxia' })).not.toBeChecked()
})

test('Continue resumes reading at the saved page (GET /api/library/continue)', async ({ page }) => {
  await page.route('**/api/library/continue', (r) =>
    r.fulfill({
      json: {
        items: [{
          drama_id: 2, title_en: "Heaven Official's Blessing", title_zh: '天官赐福', percent_complete: 42.4,
          last_page: 2, last_accessed_at: '2026-09-29T12:00:00', has_cover_art: false,
        }],
      },
    }),
  )
  // No workspace activity, so the reading entry is the only one.
  await page.route('**/api/library/recent', (r) => r.fulfill({ json: { items: [] } }))
  await page.goto('/')
  const shelf = page.getByRole('region', { name: 'Continue' })
  await expect(shelf.getByRole('listitem')).toHaveCount(1)
  await expect(shelf).toContainText('Reading · page 2 · 42%')
  const read = shelf.getByRole('link', { name: "Read from page 2: Heaven Official's Blessing", exact: true })
  await expect(read).toHaveText('Read from page 2')
  await expect(read).toHaveAttribute('href', '#/read/2')
})

test('Reading history Clear is a two-step PC-only action inside Library tools', async ({ page }) => {
  let history = { items: [{ drama_id: 1, line_idx: 3, percent_complete: 10, accessed_at: '2026-09-29T12:00:00', title_en: 'Grandmaster of Demonic Cultivation', title_zh: null }] }
  const bodies: unknown[] = []
  await page.route('**/api/library/history', (r) => r.fulfill({ json: history }))
  await page.route('**/api/library/history/clear', (r) => {
    bodies.push(r.request().postDataJSON())
    history = { items: [] }
    return r.fulfill({ json: { cleared: true, removed: 1 } })
  })
  await page.goto('/#/library-tools?tab=activity')
  const section = tools(page).getByRole('region', { name: 'Reading history' })
  await expect(section.getByRole('listitem')).toHaveCount(1)
  await section.getByRole('button', { name: 'Clear reading history' }).click()
  expect(bodies).toEqual([])
  await section.getByRole('button', { name: 'Confirm clear reading history' }).click()
  await expect(tools(page).locator('summary', { hasText: 'Reading history' })).toHaveCount(0)
  expect(bodies).toEqual([{ confirm: true }])
})

test('Reading history on a remote device: no Clear button', async ({ page }) => {
  await page.route('**/api/meta', (r) => r.fulfill({ json: {
    app: 'Baihe Studio', api_version: '0.1', environment: 'production', local: false } }))
  await page.route('**/api/library/history', (r) => r.fulfill({ json: { items: [
    { drama_id: 1, line_idx: 3, percent_complete: 10, accessed_at: '2026-09-29T12:00:00', title_en: 'Grandmaster of Demonic Cultivation', title_zh: null },
  ] } }))
  await page.goto('/#/library-tools?tab=activity')
  const section = tools(page).getByRole('region', { name: 'Reading history' })
  await expect(section).not.toContainText('PC only')
  await expect(section.getByRole('button', { name: 'Clear reading history' })).toHaveCount(0)
})

test('Library header holds one + Add link to Find & Add and no Add box; Library tools lives in the rail or drawer (no Saved manga item)', async ({ page }) => {
  await page.setViewportSize({ width: 800, height: 900 })
  await page.goto('/')
  const head = page.locator('.page-head')
  await expect(page.getByTestId('stats')).toBeVisible()
  await expect(page.getByRole('region', { name: 'Add' })).toHaveCount(0)
  await expect(head.getByRole('link')).toHaveCount(1)
  await expect(head.getByRole('link', { name: '+ Add', exact: true })).toHaveAttribute('href', '#/make-subtitles')
  await expect(head.getByRole('button', { name: 'New title' })).toHaveCount(0)
  await expect(head.getByRole('link', { name: 'Saved manga' })).toHaveCount(0)
  await expect(head.getByRole('link', { name: 'Library tools' })).toHaveCount(0)
  await openMenu(page)
  await expect(navLink(page, 'Saved manga')).toHaveCount(0)
  await expect(navLink(page, 'Library tools')).toBeVisible()
  await page.setViewportSize({ width: 1280, height: 900 })
  await expect(navLink(page, 'Saved manga')).toHaveCount(0)
  await expect(navLink(page, 'Library tools')).toBeVisible()
  await expect(head.getByRole('link', { name: 'Saved manga' })).toHaveCount(0)
})

test('Library keeps only a summary and links to Library tools', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('stats')).toBeVisible()
  await expect(page.getByRole('region', { name: 'Library tools' })).toHaveCount(0)
  await expect(page.getByRole('tab', { name: 'Backup' })).toHaveCount(0)
  await page.getByRole('navigation').getByRole('link', { name: 'Library tools', exact: true }).first().click()
  await expect(page.getByRole('heading', { name: 'Library tools', level: 1 })).toBeVisible()
  await expect(page.getByRole('tab', { name: 'Backup' })).toBeVisible()
  // One way up: the breadcrumb (no second Back to Library button beside the title).
  await expect(page.getByRole('link', { name: 'Back to Library' })).toHaveCount(0)
  await page.mouse.move(900, 500) // off the floating rail, which stays open under the pointer
  await page.getByRole('navigation', { name: 'Breadcrumb' }).getByRole('link', { name: 'Library' }).click()
  await expect(page.getByTestId('drama-count')).toBeVisible()
})

test('title names use the text font; Traditional Chinese takes Taiwan fonts', async ({ page }) => {
  await page.goto('/')
  const name = dramas(page).getByRole('link', { name: 'Signal', exact: true }).first()
  await expect(name).toBeVisible()
  const style = await name.evaluate((el) => ({ family: getComputedStyle(el).fontFamily, weight: getComputedStyle(el).fontWeight, lang: el.getAttribute('lang') }))
  expect(style.family).toMatch(/^Figtree,/)
  expect(style.weight).toBe('650')
  expect(style.lang).toBeNull()
  // The CSS alone: a name or line marked zh-Hant gets the Taiwan stack, a zh-Hans one the mainland stack.
  const families = await page.evaluate(() => {
    const probe = (lang: string, cls: string) => {
      const el = document.createElement('span')
      el.className = cls
      el.lang = lang
      el.textContent = '臺灣'
      document.body.append(el)
      const family = getComputedStyle(el).fontFamily
      el.remove()
      return family
    }
    return { titleHant: probe('zh-Hant', 'table-title'), lineHant: probe('zh-Hant', ''), lineHans: probe('zh-Hans', '') }
  })
  expect(families.titleHant).toContain('Microsoft JhengHei UI')
  expect(families.lineHant).toContain('PingFang TC')
  expect(families.lineHans).toContain('PingFang SC')
  expect(families.lineHans).not.toContain('PingFang TC')
})

test('Show covers off drops the card pictures, asks for no cover, and is remembered', async ({ page }) => {
  await page.route('**/api/library/dramas*', async (route) => {
    const res = await route.fetch()
    const body = await res.json()
    return route.fulfill({ response: res, json: { ...body, items: body.items.map((d: object) => ({ ...d, has_cover_art: true })) } })
  })
  const coverAsks: string[] = []
  await page.route('**/api/dramas/*/cover*', (route) => {
    coverAsks.push(route.request().url())
    return route.fulfill({ status: 404, body: '' })
  })
  await page.goto('/')
  await page.getByRole('radio', { name: 'Cards' }).check()
  const toggle = page.getByRole('switch', { name: 'Show covers' })
  await expect(toggle).toHaveAttribute('aria-checked', 'true')
  await expect(dramas(page).locator('.drama-card .drama-tile')).toHaveCount(3)

  await toggle.click()
  await expect(dramas(page).locator('.drama-card .drama-tile')).toHaveCount(0)
  await expect(dramas(page).getByRole('link', { name: 'Signal', exact: true })).toBeVisible()

  coverAsks.length = 0
  await page.reload()
  await expect(page.getByRole('switch', { name: 'Show covers' })).toHaveAttribute('aria-checked', 'false')
  await expect(dramas(page).locator('.drama-card')).toHaveCount(3)
  await page.getByRole('radio', { name: 'Covers' }).check()
  await expect(dramas(page).locator('.drama-tile img')).toHaveCount(0)
  await page.getByRole('radio', { name: 'List' }).check()
  await expect(page.getByRole('switch', { name: 'Show covers' })).toHaveCount(0)
  expect(coverAsks).toEqual([])
})
