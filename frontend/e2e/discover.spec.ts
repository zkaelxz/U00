import { expect, test, type Page } from '@playwright/test'

import { CATALOGUE_TAB_ENABLED } from '../src/pages/discover/discoverFormat'
import { mockDiscover, openTab, posts } from './discoverMocks'

// Desktop: the Discover page (#/discover). Every /api/discover call is mocked (discoverMocks.ts).

const openSection = async (page: Page, title: string) => {
  const summary = page.locator('summary').filter({ has: page.locator('.section-title', { hasText: new RegExp(`^${title}$`) }) })
  if ((await summary.locator('xpath=..').getAttribute('open')) === null) await summary.click()
}

// The Catalogue tab is hidden while CATALOGUE_TAB_ENABLED is false, and that constant is compiled into the
// bundle, so these tests (tagged @catalogue) run in the 'catalogue' project against a build that has it on
// (playwright.config.ts, vite.config.ts) rather than in the default build.
const catalogueTest = test

catalogueTest('nav entry, empty catalogue loads starter titles, search and filters @catalogue', async ({ page }) => {
  const s = await mockDiscover(page, { titles: [] })
  await page.goto('/#/discover')
  await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Add', exact: true })).toHaveAttribute('aria-current', 'page')
  await expect(page.getByTestId('catalog-count')).toHaveText('Your catalogue is empty.')
  await page.getByRole('button', { name: 'Load starter titles' }).click()
  await expect(page.getByText('Added 2 starter titles.')).toBeVisible()
  await expect(page.getByTestId('catalog-count')).toHaveText('2 of 2 saved titles')

  await page.getByRole('searchbox', { name: 'Search saved titles' }).fill('moon')
  await expect(page.getByTestId('catalog-count')).toHaveText('1 of 2 saved titles matching “moon”')
  await page.getByRole('searchbox', { name: 'Search saved titles' }).fill('')
  await page.getByLabel('Language', { exact: true }).first().selectOption('zh')
  await expect(page.getByTestId('catalog-list').getByRole('listitem')).toHaveCount(1)
  await expect.poll(() => s.calls.some((c) => c.path === '/api/discover/titles?language=zh')).toBe(true)

  const card = page.getByTestId('catalog-list').getByRole('listitem').first()
  await card.getByText('Details').click()
  await expect(card.getByText('A general and a princess.')).toBeVisible()
  await expect(card.getByRole('link', { name: 'example.cn' })).toHaveAttribute('href', 'https://example.cn/t/1')
  expect(s.unmocked).toEqual([])
})

test('a failed engine list says so and can be retried, instead of claiming no engine is set up', async ({ page }) => {
  const s = await mockDiscover(page, { enginesFail: true })
  await page.goto('/#/discover')
  const banner = page.getByRole('alert').filter({ hasText: 'Could not load this.' })
  await expect(banner).toBeVisible()
  await expect(page.getByTestId('no-engine')).toHaveCount(0)
  s.enginesFail = false
  await banner.getByRole('button', { name: 'Retry' }).click()
  await expect(banner).toHaveCount(0)
  await expect(page.getByLabel('AI engine', { exact: true })).toBeVisible()
  expect(s.unmocked).toEqual([])
})

test('opening the page makes no 404 request to /api/discover', async ({ page }) => {
  const notFound: string[] = []
  page.on('response', (r) => {
    if (r.status() === 404 && new URL(r.url()).pathname.startsWith('/api/discover/')) notFound.push(r.url())
  })
  const s = await mockDiscover(page)
  await page.goto('/#/discover')
  if (CATALOGUE_TAB_ENABLED) await expect(page.getByTestId('catalog-count')).toBeVisible()
  // Bulk import sits under Add titles, which is shown only with the Catalogue.
  if (CATALOGUE_TAB_ENABLED) await expect.poll(() => s.calls.some((c) => c.path.endsWith('/bulk-extract/result'))).toBe(true)
  await expect.poll(() => s.calls.some((c) => c.path.endsWith('/navigation-help/result'))).toBe(true)
  expect(notFound).toEqual([])
})

catalogueTest('add to Library, already-added 409, PC-only remove @catalogue', async ({ page }) => {
  const s = await mockDiscover(page)
  await page.goto('/#/discover')
  const list = page.getByTestId('catalog-list')
  await list.getByRole('button', { name: 'Add 女将军和长公主 to Library' }).click()
  await expect(page.getByText('Added “The General and the Princess” to your Library.')).toBeVisible()
  await expect(list.getByRole('link', { name: 'In your Library — open' })).toHaveAttribute('href', '#/drama/42')

  s.importConflict = true
  await list.getByRole('button', { name: 'Add 月の庭 to Library' }).click()
  await expect(page.getByText('That title is already in your Library.')).toBeVisible()
  await expect(list.getByRole('link', { name: 'In your Library — open' }).nth(1)).toHaveAttribute('href', '#/drama/3')

  await list.getByRole('button', { name: 'Remove 月の庭' }).click()
  await list.getByRole('button', { name: /Confirm remove 月の庭/ }).click()
  await expect(list.getByRole('listitem')).toHaveCount(1)
  const del = posts(s, '/titles/2/delete')
  expect(del).toHaveLength(1)
  expect(del[0].body).toEqual({ confirm: true })
  expect(del[0].headers['x-baihe-local']).toBe('1')
  expect(s.unmocked).toEqual([])
})

catalogueTest('remote viewer: no remove button @catalogue', async ({ page }) => {
  await mockDiscover(page, { local: false })
  await page.goto('/#/discover')
  await expect(page.getByTestId('catalog-list').getByText('Deleting is PC only.')).toHaveCount(0)
  await expect(page.getByRole('button', { name: /^Remove / })).toHaveCount(0)
})

test('find on platforms translates an English title with the picked engine', async ({ page }) => {
  const s = await mockDiscover(page)
  await page.goto('/#/discover')
  await openTab(page, 'Find a title')
  // Only engines the Discover routes accept are offered.
  const picker = page.getByLabel('AI engine', { exact: true })
  await expect(picker.locator('option')).toHaveText(['Claude', 'Ollama (free)'])
  await picker.selectOption('ollama')
  await page.getByRole('searchbox', { name: 'Title to find' }).fill('The General')
  await page.getByRole('button', { name: 'Find', exact: true }).click()
  await expect(page.getByText('Searching Chinese platforms for: 女将军')).toBeVisible()
  await expect(page.getByTestId('search-links').getByRole('link')).toHaveCount(2)
  expect(posts(s, '/translate-query')[0].body).toEqual({ q: 'The General', engine: 'ollama' })
  expect(s.calls.some((c) => c.path.startsWith('/api/discover/search-links?q=%E5%A5%B3%E5%B0%86%E5%86%9B'))).toBe(true)

  // A second Find with the same text reuses the translation.
  await page.getByRole('button', { name: 'Find', exact: true }).click()
  await expect(page.getByTestId('search-links')).toBeVisible()
  expect(posts(s, '/translate-query')).toHaveLength(1)

  await page.getByLabel('Genre').selectOption('any')
  await page.getByRole('textbox', { name: 'JJWXC tag' }).fill('言情')
  await page.getByRole('button', { name: 'Find', exact: true }).click()
  await expect.poll(() => s.calls.some((c) => c.path.includes('genre=any&tag=%E8%A8%80%E6%83%85'))).toBe(true)

  await page.getByText('Known official platforms').click()
  const platforms = page.getByTestId('platforms')
  await expect(platforms.getByRole('link', { name: 'JJWXC (晋江文学城)' })).toHaveAttribute('target', '_blank')
  // A non-http address is shown as text, never linked.
  await expect(platforms.getByText('Bad link site')).toBeVisible()
  await expect(platforms.getByRole('link', { name: 'Bad link site' })).toHaveCount(0)
  await page.screenshot({ path: 'test-results/discover-desktop.png', fullPage: true })
  expect(s.unmocked).toEqual([])
})

test('baihehub search falls back to a browser link; navigation helper shows steps', async ({ page }) => {
  const s = await mockDiscover(page)
  await page.goto('/#/discover')
  await openTab(page, 'Find a title')
  await openSection(page, 'Search baihehub')
  await page.getByRole('searchbox', { name: 'Title to search' }).fill('长公主')
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  const bh = page.getByTestId('baihehub-result')
  await expect(bh.getByRole('link', { name: 'Run this search in your browser' })).toHaveAttribute('href', 'https://baihehub.com/search?q=x')
  expect(posts(s, '/translate-query')).toHaveLength(0) // already Chinese

  await openSection(page, 'Open a site or explain a page')
  const go = page.getByRole('button', { name: 'Explain this page' })
  await expect(go).toBeDisabled()
  const open = page.getByRole('button', { name: 'Open site' })
  await expect(open).toBeDisabled()
  await page.getByLabel('Start from a known site').selectOption({ label: 'JJWXC (晋江文学城)' })
  await expect(page.getByLabel('Page URL', { exact: true })).toHaveValue('https://www.jjwxc.net')
  await expect(page.getByRole('link', { name: 'Open site' })).toHaveAttribute('href', /^https:\/\/www\.jjwxc\.net\/?$/)
  await expect(page.getByRole('link', { name: 'Open site' })).toHaveAttribute('target', '_blank')
  await expect(go).toBeDisabled()
  await page.getByLabel('What are you trying to do?').fill('find audio dramas')
  await go.click()
  const result = page.getByTestId('nav-result')
  await expect(result.getByText(/Click \*\*广播剧\*\*/)).toBeVisible()
  await result.getByText('Translated page labels (2)').click()
  await expect(result.getByText('广播剧 → Audio dramas')).toBeVisible()
  expect(posts(s, '/navigation-help')[0].body).toEqual({
    url: 'https://www.jjwxc.net', goal: 'find audio dramas', target_language: 'English', engine: 'claude',
  })
  expect(s.unmocked).toEqual([])
})

catalogueTest('add a title from a URL suggestion, then by hand @catalogue', async ({ page }) => {
  const s = await mockDiscover(page)
  await page.goto('/#/discover')
  await openTab(page, 'Add titles')
  await page.getByLabel('Fill from a page (optional)').fill('https://example.cn/snow')
  await page.getByRole('button', { name: 'Read page' }).click()
  await expect(page.getByLabel('Title (original language)')).toHaveValue('雪夜')
  await expect(page.getByLabel('Title (English)')).toHaveValue('Snow Night')
  await page.getByLabel('Media type').selectOption('audio_drama')
  await page.getByRole('button', { name: 'Add to catalogue' }).click()
  await expect(page.getByText('Added “雪夜” to your catalogue.')).toBeVisible()
  expect(posts(s, '/api/discover/titles')[0].body).toEqual({
    title_original: '雪夜', title_en: 'Snow Night', author: 'Lin', tags: '', summary_en: 'Two girls, one winter.',
    source_name: 'url', source_url: 'https://example.cn/snow', language: 'zh', media_type: 'audio_drama',
  })
  if (CATALOGUE_TAB_ENABLED) await expect(page.getByTestId('catalog-count')).toHaveText('3 of 3 saved titles')

  // By hand: the title is required.
  await page.getByRole('button', { name: 'Add to catalogue' }).click()
  await expect(page.getByText('Enter the title in its original language.')).toBeVisible()
  expect(posts(s, '/api/discover/titles')).toHaveLength(1)
  expect(s.unmocked).toEqual([])
})

catalogueTest('bulk import: pattern, extract job, review, add @catalogue', async ({ page }) => {
  const s = await mockDiscover(page)
  await page.goto('/#/discover')
  await openTab(page, 'Add titles')
  await openSection(page, 'Bulk import from listing pages')
  await page.getByText('Fill in page URLs from a pattern').click()
  await page.getByLabel('URL pattern').fill('https://www.jjwxc.net/tag.php?page={page}')
  await page.getByLabel('To page').fill('2')
  await page.getByRole('button', { name: 'Fill in 2 URLs' }).click()
  await expect(page.getByRole('textbox', { name: 'Listing page URLs' })).toHaveValue(
    'https://www.jjwxc.net/tag.php?page=1\nhttps://www.jjwxc.net/tag.php?page=2',
  )
  await page.getByRole('button', { name: 'Extract entries' }).click()
  await expect(page.getByText(/Read 1 of 2 pages/)).toBeVisible()
  expect(posts(s, '/bulk-extract')[0].body).toEqual({
    urls: ['https://www.jjwxc.net/tag.php?page=1', 'https://www.jjwxc.net/tag.php?page=2'],
    source_label: 'jjwxc_baihe_tag', engine: 'claude',
  })
  s.bulk = 'done'
  const review = page.getByTestId('bulk-review')
  await expect(review.getByText('Review 3 entries')).toBeVisible()
  await expect(review.getByText('1 of 2 pages couldn\'t be read:')).toBeVisible()
  await expect(review.getByText(/build their listings with JavaScript/)).toBeVisible()
  await review.getByRole('checkbox', { name: /青梅/ }).uncheck()
  await review.getByRole('button', { name: 'Add 2 to catalogue' }).click()
  await expect(review.getByText('Added 1 title to your catalogue (1 already there).')).toBeVisible()
  const body = posts(s, '/bulk-commit')[0].body as { entries: { entry_id: string }[]; source_label: string }
  expect(body.entries.map((e) => e.entry_id)).toEqual(['r-0', 'r-2'])
  expect(body.source_label).toBe('jjwxc_baihe_tag')
  expect(s.unmocked).toEqual([])
})

const noEngine = [{ name: 'fake_mt', label: 'Fake MT', free: false, models: null, key_configured: true }]

test('no configured engine: finding a title says what is missing', async ({ page }) => {
  await mockDiscover(page, { engines: noEngine })
  await page.goto('/#/discover')
  await expect(page.getByTestId('no-engine')).toBeVisible()
  await openTab(page, 'Find a title')
  await expect(page.getByText('No AI engine is set up, so the title is searched as typed.')).toBeVisible()
})

catalogueTest('no configured engine: bulk import cannot extract @catalogue', async ({ page }) => {
  await mockDiscover(page, { engines: noEngine })
  await page.goto('/#/discover')
  await openTab(page, 'Add titles')
  await openSection(page, 'Bulk import from listing pages')
  await expect(page.getByRole('button', { name: 'Extract entries' })).toBeDisabled()
})

catalogueTest('tabs: first tab by default, remembered choice, one panel at a time @catalogue', async ({ page }) => {
  await mockDiscover(page)
  await page.goto('/#/discover')
  const tabs = page.getByRole('tablist', { name: 'Discover tasks' }).getByRole('tab')
  await expect(tabs).toHaveText(['Catalogue', 'Find a title', 'Add titles'])
  await expect(tabs.first()).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByTestId('catalog-list')).toBeVisible()
  await expect(page.getByRole('searchbox', { name: 'Title to find' })).toBeHidden()
  await openTab(page, 'Find a title')
  await expect(page.getByTestId('catalog-list')).toBeHidden()
  await expect(page.getByRole('searchbox', { name: 'Title to find' })).toBeVisible()
  await page.reload()
  await expect(page.getByRole('tab', { name: 'Find a title' })).toHaveAttribute('aria-selected', 'true')
  await page.getByRole('tab', { name: 'Find a title' }).press('ArrowRight')
  await expect(page.getByRole('tab', { name: 'Add titles' })).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByLabel('Fill from a page (optional)')).toBeVisible()
})

// Add titles only fills the Catalogue, so both are hidden together and Find a title is the whole page.
test('with the Catalogue hidden there are no tabs, and Find a title shows whatever tab was saved', async ({ page }) => {
  test.skip(CATALOGUE_TAB_ENABLED, 'only meaningful while the Catalogue is hidden')
  await mockDiscover(page)
  await page.addInitScript(() => window.localStorage.setItem('baihe.discover.tab', 'add'))
  await page.goto('/#/discover')
  await expect(page.getByRole('searchbox', { name: 'Title to find' })).toBeVisible()
  await expect(page.getByRole('tablist', { name: 'Discover tasks' })).toHaveCount(0)
  await expect(page.getByRole('heading', { name: 'Add a title' })).toHaveCount(0)
  await expect(page.getByTestId('catalog-list')).toHaveCount(0)
})

catalogueTest('the chosen Discover tab is remembered, and an old saved choice is still read @catalogue', async ({ page }) => {
  await mockDiscover(page)
  await page.goto('/#/discover')
  await page.getByRole('tab', { name: 'Add titles' }).click()
  await page.reload()
  await expect(page.getByRole('tab', { name: 'Add titles' })).toHaveAttribute('aria-selected', 'true')

  await page.evaluate(() => {
    window.localStorage.removeItem('baihe.pref.discover.tab')
    window.localStorage.setItem('baihe.discover.tab', 'find')
  })
  await page.reload()
  await expect(page.getByRole('tab', { name: 'Find a title' })).toHaveAttribute('aria-selected', 'true')
})

test('a member does not see the Genre filter on Find a title', async ({ page }) => {
  await mockDiscover(page)
  await page.route('**/api/auth/me', (r) => r.fulfill({ json: {
    auth_enabled: true, signed_in: true, sign_in_configured: true, zone: 'internet',
    user: { id: 5, email: 'kim@example.com', display_name: 'Kim', is_admin: false, is_local_owner: false },
    permissions: ['library.read'],
  } }))
  await page.goto('/#/discover')
  await openTab(page, 'Find a title')
  await expect(page.getByRole('searchbox', { name: 'Title to find' })).toBeVisible()
  await expect(page.getByLabel('Genre')).toHaveCount(0)
})
