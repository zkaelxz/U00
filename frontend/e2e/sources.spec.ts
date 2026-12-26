import { expect, test, type Page } from '@playwright/test'

import { json } from './mockHelpers'
import { placeholderSpare } from './placeholderFits'
import { mockAccess } from './sourcesAccessMocks'
import { enableDeveloperMode, nextFrames } from './sourceHelpers'
import { SERIES_LINKS, SETTINGS, SILENT_SERIES, browseBox, mockMoves, mockSources, openManage, posted, searchResult } from './sourcesMocks'

// Sources page (#/sources), desktop. Every search/series/job/settings write
// is mocked (sourcesMocks.ts); nothing here reaches a real site.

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

test('nav, header, empty-state and disabled reasons', async ({ page }) => {
  const s = await mockSources(page)
  await page.goto('/#/sources')
  await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Online', exact: true })).toHaveAttribute('aria-current', 'page')
  await expect(page.getByRole('heading', { level: 1, name: 'Browse' })).toBeVisible()
  // One level of tabs; the sites summary lives on Sites, with one line leading there from Sources.
  await expect(page.getByRole('tab')).toHaveText(['Sources', 'Sites'])
  await expect(page.getByRole('tab', { name: 'Sources' })).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByTestId('sources-summary')).toHaveCount(0)
  await expect(page.getByRole('tabpanel').getByRole('link', { name: 'Sites' })).toBeVisible()
  await page.getByRole('tab', { name: 'Sites' }).click()
  await expect(page).toHaveURL(/#\/sources\?tab=manage$/)
  await expect(page.getByTestId('sources-summary')).toHaveText('3 sources on · 2 searchable · 1 paused · 3–8 s gap · cache: Keep originals')
  await expect(page.getByTestId('sources-summary').locator('.pill-warn')).toHaveText('1 paused')
  await page.getByRole('tab', { name: 'Sources' }).click()
  await expect(page).toHaveURL(/#\/sources$/)
  const search = page.getByRole('button', { name: 'Search', exact: true })
  await expect(search).toBeDisabled()
  await expect(page.getByText('Still needed: a title or a link.')).toBeVisible()

  // One box: a link turns Search into Open link. Typing one fetches nothing, and Clear link empties the box.
  await expect(page.getByRole('searchbox')).toHaveCount(1)
  await browseBox(page).fill('https://alpha.example/a/c2')
  await expect(page.getByRole('button', { name: 'Open link' })).toBeEnabled()
  await expect(search).toHaveCount(0)
  await page.getByRole('button', { name: 'Clear link' }).click()
  await expect(browseBox(page)).toHaveValue('')
  await expect(browseBox(page)).toBeFocused()
  expect(s.calls.filter((c) => c.method === 'POST')).toEqual([])

  // Search in starts closed, with its state on the row: untick both searchable sources.
  await browseBox(page).fill('Heaven')
  await expect(page.getByRole('switch', { name: 'Alpha Comics' })).toBeHidden()
  await expect(page.getByText('Your Library and all 2 searchable sources')).toBeVisible()
  await page.getByText('Search in', { exact: true }).click()
  await page.getByRole('switch', { name: 'Alpha Comics' }).click()
  await page.getByRole('switch', { name: 'Beta Novels' }).click()
  await expect(page.getByRole('switch', { name: 'Beta Novels' })).not.toBeChecked()
  await expect(page.getByText('Still needed: at least one source.')).toBeVisible()
  await page.getByRole('switch', { name: 'Beta Novels' }).click()
  await expect(page.getByRole('switch', { name: 'Beta Novels' })).toBeChecked()
  await expect(search).toBeEnabled()

  // No Import/Track anywhere.
  await expect(page.getByRole('button', { name: /Import|Track$/ })).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})

test('search: running line, cancel, results, per-source errors, series', async ({ page }) => {
  const s = await mockSources(page, {
    tracked: [{ source: 'alpha', series_id: 'a0', title: 'Heaven Book 1', url: '', drama_id: null, last_checked: null, last_check_error: null }],
    library: [
      { id: 5, title_zh: '天堂', title_en: 'Heaven Kept', media_type: 'manhua', read_percent: 40, has_cover_art: false, custom_tags: [] },
      // Browse searches comic and novel sites, so an audio drama in the Library is no match here.
      { id: 6, title_zh: '天堂之声', title_en: 'Heaven Voices', media_type: 'audio_drama', read_percent: 0, has_cover_art: false, custom_tags: [] },
    ],
  })
  await page.goto('/#/sources')
  await browseBox(page).fill('Heaven')
  await browseBox(page).press('Enter')
  await expect(page.getByText(/Searching… 10%/)).toBeVisible()
  await expect(page.getByText('Each source is paced, so this can take a minute.')).toBeVisible()
  // All sources ticked: `sources` is left out.
  expect(posted(s, '/api/sources/search')[0].body).toEqual({ query: 'Heaven' })
  // The Library answers first; Clear waits for the sites, since it can't stop their search (Cancel does).
  await expect(page.getByTestId('search-results').getByRole('list', { name: 'In your Library' })).toBeVisible()
  await expect(page.getByTestId('search-results').getByRole('button', { name: 'Clear' })).toHaveCount(0)

  await page.getByRole('button', { name: 'Cancel' }).click()
  expect(posted(s, '/api/jobs/sources_search/cancel')).toHaveLength(1)
  await expect(page.getByText('Results for "Heaven" · 2 sources had problems')).toBeVisible()
  // The box also searched the Library: those matches come first, then one row per site with its status.
  expect(s.calls.some((c) => c.path === '/api/library/dramas?search=Heaven')).toBe(true)
  const lists = page.getByTestId('search-results').locator('ul.source-results')
  await expect(lists.first()).toHaveAccessibleName('In your Library')
  await expect(lists.first().getByRole('link', { name: 'Open Heaven Kept in your Library' })).toHaveAttribute('href', '#/drama/5')
  await expect(lists.first()).toContainText('Manhua · 40% read')
  await expect(lists.first()).not.toContainText('Heaven Voices')
  await expect(lists.nth(1)).toHaveAccessibleName('On sites')
  await expect(lists.nth(1).locator('li').first()).toContainText('Alpha Comics · Chinese')
  await expect(lists.nth(1).locator('li').first()).toContainText('works well')
  await expect(page.getByText('Beta Novels is paused after repeated failures. Try again in 4 min.')).toBeVisible()
  await expect(page.getByText('Alpha Comics hides some works. Turn on Adult works in Sites.')).toBeVisible()
  // Covers load only from the app's own route (the PC fetches them at the site's pace), never from the site's address.
  await expect(page.locator('img.source-cover').first()).toHaveAttribute('src', /\/api\/sources\/alpha\/cover\?series_id=a0$/)
  await expect(page.locator('img:not(.source-cover)')).toHaveCount(0)
  expect(s.calls.some((c) => c.path.includes('alpha.example'))).toBe(false)
  await expect(page.getByRole('button', { name: /^Import|^Track/ })).toHaveCount(0)

  // Open a series: title, chapter count, focus on the heading.
  const opener = page.getByRole('button', { name: 'Open on Alpha Comics' }).first()
  await opener.click()
  const panel = page.getByRole('region', { name: 'Series' })
  await expect(panel.getByRole('heading', { level: 2, name: 'Heaven Book 1' })).toBeFocused()
  await expect(panel.getByText('Alpha Comics · 124 chapters · Ongoing · Chinese')).toBeVisible()
  expect(posted(s, '/api/sources/alpha/series')[0].body).toEqual({ series_id: 'a0' })
  await expect(panel.getByText('Tracked', { exact: true })).toBeVisible()
  // 100 shown first; the last group appears with Show all.
  await expect(panel.getByRole('heading', { level: 3, name: 'Main' })).toBeVisible()
  await expect(panel.getByRole('heading', { level: 3, name: 'Extras' })).toHaveCount(0)
  await panel.getByRole('button', { name: 'Show all 124' }).click()
  await expect(panel.getByRole('heading', { level: 3, name: 'Extras' })).toBeVisible()
  await expect(panel.getByRole('link', { name: 'Open on site ↗' })).toHaveAttribute('rel', 'noopener noreferrer')
  // Results stay visible next to the series on desktop.
  await expect(page.getByTestId('search-results')).toBeVisible()
  await expect(page.locator('img:not(.source-cover)')).toHaveCount(0)

  // Close returns focus to the opener.
  await panel.getByRole('button', { name: 'Close' }).click()
  await expect(panel).toHaveCount(0)
  await expect(opener).toBeFocused()
  expect(s.unmocked).toEqual([])
})

test('browse a site: Popular with covers from the app, the next page, and a row opens the series', async ({ page }) => {
  const s = await mockSources(page)
  const sites = (await import('./sourcesMocks')).SOURCES.map((x) => (x.name === 'alpha' ? { ...x, supports: { ...x.supports, popular: true } } : x))
  await page.route(/\/api\/sources(\?.*)?$/, (route) => json(route, sites))
  const browse: { kind: string; page: number }[] = []
  let shown = 1
  await page.route(/\/api\/sources\/alpha\/browse$/, (route) => {
    browse.push(route.request().postDataJSON() as { kind: string; page: number })
    shown = browse[browse.length - 1].page
    return json(route, { job_id: 'sources_browse' })
  })
  await page.route(/\/api\/sources\/jobs\/sources_browse\/result$/, (route) => json(route, {
    job_id: 'sources_browse', status: 'done', progress: 1, message: null,
    result: { kind: 'browse', source: 'alpha', list: 'popular', page: shown, entries: [{ source: 'alpha', series_id: `p${shown}`, title: `Popular ${shown}`, url: 'https://alpha.example/p', cover_url: 'https://alpha.example/p.jpg' }] },
  }))
  await page.route('**/api/dramas', (r) => (r.request().method() === 'POST' ? r.fulfill({ status: 201, json: { id: 77 } }) : r.fallback()))
  await page.route('**/api/sources/tracked', (r) => (r.request().method() === 'POST' ? r.fulfill({ json: [] }) : r.fallback()))
  await page.route('**/api/sources/tracked/auto-import', (r) => r.fulfill({ json: [] }))
  await page.goto('/#/sources')
  const panel = page.getByRole('region', { name: 'Browse a site' })
  await panel.getByRole('button', { name: 'Alpha Comics', exact: true }).click()
  await expect(panel.getByRole('button', { name: 'Latest' })).toHaveCount(0)
  await expect(panel.getByRole('button', { name: 'Popular 1', exact: true })).toBeVisible()
  await expect(panel.locator('img.source-cover')).toHaveAttribute('src', /\/api\/sources\/alpha\/cover\?series_id=p1$/)
  await panel.getByRole('button', { name: 'Add to Library: Popular 1' }).click()
  await expect(panel.getByLabel('In your Library')).toBeVisible()
  await panel.getByRole('button', { name: 'Load more' }).click()
  // The next page is added under the first, not swapped for it.
  await expect(panel.getByRole('button', { name: 'Popular 2', exact: true })).toBeVisible()
  await expect(panel.getByRole('button', { name: 'Popular 1', exact: true })).toBeVisible()
  expect(browse).toEqual([{ kind: 'popular', page: 1 }, { kind: 'popular', page: 2 }])
  expect(s.calls.some((c) => c.path.includes('alpha.example'))).toBe(false)
  await panel.getByRole('button', { name: 'Popular 2', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Series' })).toBeVisible()
})

test('browse a site: Search points the one box at that site, and Search all sources widens it again', async ({ page }) => {
  const s = await mockSources(page)
  const sites = (await import('./sourcesMocks')).SOURCES.map((x) => (x.name === 'alpha' ? { ...x, supports: { ...x.supports, popular: true } } : x))
  await page.route(/\/api\/sources(\?.*)?$/, (route) => json(route, sites))
  await page.route(/\/api\/sources\/alpha\/browse$/, (route) => json(route, { job_id: 'sources_browse' }))
  await page.route(/\/api\/sources\/jobs\/sources_browse\/result$/, (route) => json(route, {
    job_id: 'sources_browse', status: 'done', progress: 1, message: null,
    result: { kind: 'browse', source: 'alpha', list: 'popular', page: 1, entries: [] },
  }))
  await page.goto('/#/sources')
  const panel = page.getByRole('region', { name: 'Browse a site' })
  await panel.getByRole('button', { name: 'Alpha Comics', exact: true }).click()
  await panel.getByRole('button', { name: 'Search Alpha Comics' }).click()
  await expect(browseBox(page)).toBeFocused()
  await expect(browseBox(page)).toBeInViewport()
  await expect(page.getByText('Searching only Alpha Comics.')).toBeVisible()
  await browseBox(page).fill('Heaven')
  await browseBox(page).press('Enter')
  await page.getByRole('button', { name: 'Cancel' }).click()
  await expect(page.getByTestId('search-results')).toBeVisible()
  expect(posted(s, '/api/sources/search')[0].body).toEqual({ query: 'Heaven', sources: ['alpha'] })

  await page.getByRole('button', { name: 'Search all sources' }).click()
  await expect(page.getByText('Searching only Alpha Comics.')).toHaveCount(0)
  await browseBox(page).press('Enter')
  await expect.poll(() => posted(s, '/api/sources/search').length).toBe(2)
  expect(posted(s, '/api/sources/search')[1].body).toEqual({ query: 'Heaven' })
})

test('browse a site: a pinned site stays pinned after a reload and the last one opened is marked', async ({ page }) => {
  await mockSources(page)
  const sites = (await import('./sourcesMocks')).SOURCES.map((x) => (x.name === 'alpha' ? { ...x, supports: { ...x.supports, popular: true } } : x))
  await page.route(/\/api\/sources(\?.*)?$/, (route) => json(route, sites))
  await page.route(/\/api\/sources\/alpha\/browse$/, (route) => json(route, { job_id: 'sources_browse' }))
  await page.route(/\/api\/sources\/jobs\/sources_browse\/result$/, (route) => json(route, {
    job_id: 'sources_browse', status: 'done', progress: 1, message: null,
    result: { kind: 'browse', source: 'alpha', list: 'popular', page: 1, entries: [] },
  }))
  await page.goto('/#/sources')
  const panel = page.getByRole('region', { name: 'Browse a site' })
  await panel.getByRole('button', { name: 'Pin Alpha Comics' }).click()
  await panel.getByRole('button', { name: 'Alpha Comics', exact: true }).click()
  await panel.getByRole('button', { name: 'All sites' }).click()
  await expect(panel.getByText('Last used')).toBeVisible()
  await page.reload()
  await expect(panel.getByRole('button', { name: 'Unpin Alpha Comics' })).toHaveAttribute('aria-pressed', 'true')
})

test('series: posted download links are listed to open, never fetched', async ({ page }) => {
  const s = await mockSources(page, { seriesLinks: SERIES_LINKS })
  const lockers: string[] = []
  page.on('request', (r) => {
    if (/baidu|lanzou/.test(r.url())) lockers.push(r.url())
  })
  await page.goto('/#/sources')
  await browseBox(page).fill('Heaven')
  await browseBox(page).press('Enter')
  await page.getByRole('button', { name: 'Cancel' }).click()
  await page.getByRole('button', { name: 'Open on Alpha Comics' }).first().click()
  const links = page.getByRole('region', { name: 'Series' }).getByRole('group', { name: 'Download links' })
  await expect(links.getByText('the app never downloads from them')).toBeVisible()
  await expect(links.getByText('Media stage → Novel text → Attach EPUB', { exact: false })).toBeVisible()
  const baidu = links.getByRole('link', { name: '百度网盘 (Baidu Pan) ↗' })
  await expect(baidu).toHaveAttribute('href', 'https://pan.baidu.com/s/1UW8fzsl6WfJ1RRIXRt_MPw')
  await expect(baidu).toHaveAttribute('rel', 'noopener noreferrer')
  await expect(baidu).toHaveAttribute('target', '_blank')
  await expect(links.getByText('roh1')).toBeVisible()
  await expect(links.getByRole('link', { name: '蓝奏云 (Lanzou) ↗' })).toBeVisible()
  await expect(links.getByText('Code')).toHaveCount(1)
  expect(lockers).toEqual([])
  expect(s.unmocked).toEqual([])
})

test('a 409 on start reattaches; a done job survives a reload; Clear empties', async ({ page }) => {
  const s = await mockSources(page)
  await page.route(/\/api\/sources\/search$/, (route) => {
    s.search = 'running'
    return route.fulfill({
      status: 409, contentType: 'application/json',
      body: JSON.stringify({ error: { code: 'conflict', message: 'A request like this is already running.', details: { job_id: 'sources_search' } } }),
    })
  })
  await page.goto('/#/sources')
  await browseBox(page).fill('Heaven')
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await expect(page.getByText(/Searching…/)).toBeVisible()
  await expect(page.getByRole('alert').filter({ hasText: 'already' })).toHaveCount(0)

  s.search = 'done'
  s.searchBody = { ...searchResult(0), errors: {} }
  await expect(page.getByText('No results for "Heaven".')).toBeVisible()

  s.searchBody = { ...searchResult(35), errors: {} }
  await page.reload()
  await expect(page.getByText('Results for "Heaven"', { exact: true })).toBeVisible()
  // One row per site: the first title is on two sites, so 30 titles make 31 rows.
  await expect(page.locator('ul.source-results > li')).toHaveCount(31)
  await page.getByRole('button', { name: 'Show 5 more' }).click()
  await expect(page.locator('ul.source-results > li')).toHaveCount(36)
  await page.getByRole('button', { name: 'Clear' }).click()
  await expect(page.getByTestId('search-results')).toHaveCount(0)
})

test('a tracked series whose site went silent: find it on another site, compare, move, and undo from the page and from its options', async ({ page }) => {
  const s = await mockSources(page, { tracked: [SILENT_SERIES] })
  const moves = await mockMoves(page, s)
  await page.goto('/#/following')
  await page.evaluate(() => localStorage.setItem('baihe.pref.sources.lastRead.alpha/a0', JSON.stringify({ chapter: 'c4', page: 2, at: 5 })))
  const place = (series: string) => page.evaluate((k) => localStorage.getItem(`baihe.pref.sources.lastRead.${k}`), series)
  const card = page.getByRole('listitem').filter({ hasText: 'Heaven Book 1' })
  const options = page.getByRole('dialog', { name: 'Heaven Book 1' })
  await expect(card).toContainText('Site not answering')
  await card.getByRole('button', { name: 'Options for Heaven Book 1' }).click()
  await expect(options.getByText(/Alpha Comics hasn't answered since .* Move this series to another site\./)).toBeVisible()
  await options.getByRole('link', { name: 'Move Heaven Book 1' }).click()

  // Find: the stored name is searched as it is, so every name kept for the series counts.
  await expect(page).toHaveURL(/#\/move-series\?source=alpha&series=a0$/)
  await expect(page.getByRole('searchbox', { name: 'Name to search for' })).toHaveValue('Heaven Book 1')
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await expect(page.getByText(/Asked 14 of 19 sites/)).toBeVisible()
  expect(posted(s, '/api/sources/tracked/migrate/search').map((c) => c.body)).toEqual([{ kind: 'tracked', source: 'alpha', series_id: 'a0' }])
  moves.finish()

  // Pick: the weak match and the site that did not answer are folded.
  const matches = page.getByRole('region', { name: 'Matches' })
  await expect(matches.getByText('2 close matches')).toBeVisible()
  await expect(matches.getByRole('listitem').first()).toContainText('Strong match Same title · same author · 118 of 120 chapters match')
  await expect(matches.getByRole('button', { name: 'Open it to compare: Heaven Book, Beta Novels' })).toBeVisible()
  await expect(matches.getByText('Heaven Side Stories')).toBeHidden()
  await matches.getByText('Show weaker matches (1)').click()
  await expect(matches.getByText('Heaven Side Stories')).toBeVisible()
  await matches.getByText("1 site didn't answer").click()
  await expect(matches.getByText('Gamma Video is paused after repeated failures. Try again in 4 min.')).toBeVisible()

  // Back from a comparison returns to the match it was opened from.
  const strong = matches.getByRole('button', { name: 'Compare: Heaven Book 1, Beta Novels' })
  await strong.click()
  const review = page.getByRole('region', { name: 'Review the move' })
  await expect(review.getByRole('heading', { name: 'Heaven Book 1' })).toBeFocused()
  await review.getByRole('button', { name: '‹ Other matches' }).click()
  await expect(strong).toBeFocused()
  await strong.click()

  // Review, then a move in two presses.
  await expect(review.getByText('118 chapters match and stay as they are.')).toBeVisible()
  await expect(review.getByText('2 are only on Alpha Comics. What you have of them stays.')).toBeVisible()
  await expect(review.getByText('3 are new on Beta Novels.')).toBeVisible()
  await expect(review.getByRole('radio', { name: /^Announce them/ })).toBeChecked()
  await review.getByRole('radio', { name: 'Mark them as already seen' }).check()
  const move = async () => {
    await review.getByRole('button', { name: 'Move Heaven Book 1' }).click()
    await review.getByRole('button', { name: 'Confirm move' }).click()
    await expect(page.getByRole('status').filter({ hasText: 'Moved to Beta Novels.' })).toBeFocused()
  }
  await move()
  expect(posted(s, '/api/sources/tracked/move').map((c) => c.body)).toEqual([
    { source: 'alpha', series_id: 'a0', new_source: 'beta', new_series_id: 'b0', mark_new_seen: true },
  ])
  await expect(page.getByRole('link', { name: 'Open the series' })).toHaveAttribute('href', /#\/sources\?source=beta&series=b0/)
  expect(await place('beta/b0')).toContain('"chapter":"n4","page":2')

  // Undone here, the series and the reading place are back and the matches are still listed.
  await page.getByRole('button', { name: 'Undo move Heaven Book 1' }).click()
  await page.getByRole('button', { name: 'Confirm undo the move of Heaven Book 1' }).click()
  await expect(page.getByText('The move was undone.')).toBeFocused()
  expect(await place('alpha/a0')).toContain('"chapter":"c4","page":2')

  // Moved again, its card says where it is now and its options take the move back too.
  await strong.click()
  await move()
  await page.goto('/#/following')
  await expect(card).toContainText('Beta Novels')
  await card.getByRole('button', { name: 'Options for Heaven Book 1' }).click()
  await options.getByRole('button', { name: 'Undo move Heaven Book 1' }).click()
  await options.getByRole('button', { name: 'Confirm undo the move of Heaven Book 1' }).click()
  await expect(card).toContainText('Alpha Comics')
  await expect(card.getByRole('button', { name: 'Options for Heaven Book 1' })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(options.getByRole('link', { name: 'Move Heaven Book 1' })).toBeVisible()
  await expect(options.getByRole('button', { name: 'Undo move Heaven Book 1' })).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})

test('remote: search is offered, Sites is a read-only list, no settings request', async ({ page }) => {
  const s = await mockSources(page, { local: false })
  await page.goto('/#/sources')
  await expect(page.getByText('Searching sources is PC only for now.')).toHaveCount(0)
  await expect(page.getByRole('search')).toHaveCount(1)
  await expect(page.locator('.sources-manage-panel')).toHaveCount(0)
  await page.getByRole('tab', { name: 'Sites' }).click()
  const list = page.getByRole('list', { name: 'Sources' })
  await expect(list.getByText('Alpha Comics')).toBeVisible()
  await expect(list.getByRole('switch')).toHaveCount(0)
  await list.getByRole('button', { name: 'Details: Alpha Comics' }).click()
  await expect(list.getByText('Access method')).toBeVisible()
  await expect(list.getByRole('button', { name: /Sign in|Test|Try again/ })).toHaveCount(0)
  // The page's own mount reads are issued in the same commit as a settings read would be.
  await expect.poll(() => s.calls.some((c) => c.path === '/api/sources/tracked')).toBe(true)
  expect(s.calls.filter((c) => c.path.startsWith('/api/sources/settings'))).toEqual([])
  expect(s.unmocked).toEqual([])
})

test('remote: tapping a source in the Sources list searches just that source', async ({ page }) => {
  const s = await mockSources(page, { local: false })
  await page.goto('/#/sources')
  await page.getByRole('tab', { name: 'Sites' }).click()
  await page.getByRole('list', { name: 'Sources' }).getByRole('button', { name: 'Search Alpha Comics' }).click()
  await expect(page.getByText('Searching only Alpha Comics.')).toBeVisible()
  await browseBox(page).fill('Heaven')
  await browseBox(page).press('Enter')
  await expect.poll(() => posted(s, '/api/sources/search').length).toBe(1)
  expect(posted(s, '/api/sources/search')[0].body).toEqual({ query: 'Heaven', sources: ['alpha'] })
})

test('series B on the same source while A is still running never shows A', async ({ page }) => {
  const s = await mockSources(page, { searchBody: { ...searchResult(3), errors: {} }, seriesHold: true })
  await page.goto('/#/sources')
  await browseBox(page).fill('Heaven')
  await browseBox(page).press('Enter')
  // The mocked start sets the search running; finishing it before that
  // request is handled would leave it running forever. ("Searching…" shows
  // while the start is still in flight, so it is not the signal.)
  await expect.poll(() => posted(s, '/api/sources/search').length).toBe(1)
  s.search = 'done'
  await expect(page.getByText('Results for "Heaven"', { exact: true })).toBeVisible()

  // A (a0) starts and keeps running. A double click starts it once.
  await page.getByRole('button', { name: 'Open on Alpha Comics' }).nth(0).dblclick()
  const panel = page.getByRole('region', { name: 'Series' })
  await expect(panel.getByText(/Loading the series/)).toBeVisible()
  expect(posted(s, '/api/sources/alpha/series')).toHaveLength(1)

  // Opening A again while it loads just goes to it: no new start, progress kept.
  await browseBox(page).focus()
  await page.getByRole('button', { name: 'Open on Alpha Comics' }).nth(0).click()
  await expect(panel.getByRole('heading', { level: 2, name: 'Heaven Book 1' })).toBeFocused()
  await expect(panel.getByText(/Loading the series/)).toBeVisible()
  await expect(panel.getByText(/Another series/)).toHaveCount(0)
  expect(posted(s, '/api/sources/alpha/series')).toHaveLength(1)

  // B (a1) on the same source: the server says 409 (its job id is per source).
  await page.getByRole('button', { name: 'Open on Alpha Comics' }).nth(1).click()
  await expect(panel.getByRole('heading', { level: 2, name: 'Heaven Book 2' })).toBeVisible()
  await expect(panel.getByText('Another series from Alpha Comics is still loading.')).toBeVisible()
  await expect(panel.getByText(/Loading the series/)).toHaveCount(0)

  // A finishes on the server: its chapters must not appear under B. Wait
  // for the page to receive A's finished result and render, not a fixed time.
  const aDone = page.waitForResponse(async (r) =>
    r.url().endsWith('/api/sources/jobs/sources_series_alpha/result') && (await r.json()).status === 'done')
  s.seriesHold = false
  s.series = 'done'
  await aDone
  await page.evaluate(() => new Promise<void>((r) => requestAnimationFrame(() => setTimeout(r, 0))))
  await expect(panel.getByText(/124 chapters/)).toHaveCount(0)
  await expect(panel.getByRole('heading', { level: 2, name: 'Heaven Book 2' })).toBeVisible()

  // Cancel the other one, then Try again loads B.
  s.series = 'running'
  s.seriesHold = true
  await panel.getByRole('button', { name: 'Cancel it' }).click()
  await expect.poll(() => posted(s, '/api/jobs/sources_series_alpha/cancel').length).toBe(1)
  await expect(panel.getByText('Asked the other series to stop. Try again in a moment.')).toBeVisible()
  await expect(panel.getByRole('button', { name: 'Cancel it' })).toHaveCount(0)
  await expect(panel.getByRole('button', { name: 'Try again' })).toBeVisible()
  // Before the click: B's run may finish on its first polls.
  s.seriesHold = false
  s.seriesTitle = 'Heaven Book 2'
  await panel.getByRole('button', { name: 'Try again' }).click()
  await expect(panel.getByText('Alpha Comics · 124 chapters · Ongoing · Chinese')).toBeVisible()
  expect(posted(s, '/api/sources/alpha/series').map((c) => c.body)).toEqual([
    { series_id: 'a0' }, { series_id: 'a1' }, { series_id: 'a1' },
  ])
  expect(s.unmocked).toEqual([])
})

test('on load, a finished job for another series is not shown under the remembered one', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('baihe.pref.sources.lastSeries', JSON.stringify({ source: 'alpha', series_id: 'a1', title: 'Heaven Book 2' }))
  })
  const s = await mockSources(page, { series: 'done', seriesId: 'a0' })
  await page.goto('/#/sources')
  await expect.poll(() => s.calls.some((c) => c.path === '/api/sources/jobs/sources_series_alpha/result')).toBe(true)
  // The result is answered; let React commit whatever it would render from it.
  await nextFrames(page)
  await expect(page.getByRole('region', { name: 'Series' })).toHaveCount(0)
  await expect(page.getByText(/124 chapters/)).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})

test('on load, a running job for another series shows as busy, not as loading the remembered one', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('baihe.pref.sources.lastSeries', JSON.stringify({ source: 'alpha', series_id: 'a1', title: 'Heaven Book 2' }))
  })
  const s = await mockSources(page, { series: 'running', seriesId: 'a0', seriesHold: true })
  await page.goto('/#/sources')
  const panel = page.getByRole('region', { name: 'Series' })
  await expect(panel.getByText('Another series from Alpha Comics is still loading.')).toBeVisible()
  await expect(panel.getByText(/Loading the series/)).toHaveCount(0)
  await panel.getByRole('button', { name: 'Cancel it' }).click()
  await expect.poll(() => posted(s, '/api/jobs/sources_series_alpha/cancel').length).toBe(1)
  // Once the other run has ended the panel stays, and Try again loads the remembered series.
  await expect(panel.getByText('The other series stopped loading.')).toBeVisible()
  await expect(panel.getByText(/Another series/)).toHaveCount(0)
  await panel.getByRole('button', { name: 'Try again' }).click()
  s.seriesHold = false
  s.seriesTitle = 'Heaven Book 2'
  await expect(panel.getByText('Alpha Comics · 124 chapters · Ongoing · Chinese')).toBeVisible()
  expect(posted(s, '/api/sources/alpha/series').map((c) => c.body)).toEqual([{ series_id: 'a1' }])
  expect(s.unmocked).toEqual([])
})

test('on load, a running job for the remembered series shows its loading line', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('baihe.pref.sources.lastSeries', JSON.stringify({ source: 'alpha', series_id: 'a1', title: 'Heaven Book 2' }))
  })
  const s = await mockSources(page, { series: 'running', seriesId: 'a1', seriesHold: true })
  await page.goto('/#/sources')
  const panel = page.getByRole('region', { name: 'Series' })
  await expect(panel.getByText(/Loading the series/)).toBeVisible()
  await expect(panel.getByText(/Another series/)).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})

test('source detail: last failure reads in plain words, raw type only in the tooltip', async ({ page }) => {
  const s = await mockSources(page)
  const access = await mockAccess(page, s)
  const settings = await openManage(page)
  await settings.locator('ul.source-cards > li', { hasText: 'Beta Novels' }).getByRole('button', { name: 'Details' }).click()
  const line = settings.getByText(/Last failure .* \(site down\)/)
  await expect(line).toBeVisible()
  await expect(line).toHaveAttribute('title', 'Error type: SERVER_ERROR')
  await expect(settings.locator('li.source-open')).not.toContainText('SERVER_ERROR')

  // Part by part: search works, chapter pages fail and why. Check now asks the site and shows its answer.
  const parts = settings.getByRole('group', { name: 'What works: Beta Novels' })
  const part = (name: string) => parts.getByRole('listitem').filter({ hasText: name })
  await expect(part('Search')).toContainText('Working')
  await expect(part('Search')).toContainText('Last worked 2 h ago')
  await expect(part('Chapter pages')).toContainText('Last try failed')
  await expect(part('Chapter pages')).toContainText('Last worked 2 h ago · last failed 5 min ago (site error)')
  // The same lines on a phone wrap inside the screen.
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(part('Chapter pages')).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0)
  await parts.getByRole('button', { name: 'Check now' }).click()
  await expect(part('Chapter pages')).toContainText('Last worked just now')
  await expect(part('Search')).toContainText('Not checked: this site needs more than one request here.')
  await expect(settings.getByText(/Last failure .* \(site down\)/)).toHaveCount(0)
  expect(posted(s, '/api/sources/beta/health/check')).toHaveLength(1)

  // A check that was already going when the details open updates them too, and its notes go once the pause is ended.
  const details = settings.getByRole('button', { name: 'Details: Beta Novels' })
  await details.click()
  await expect(parts).toHaveCount(0)
  Object.assign(access, { stages: 'running', stagesPause: 290 })
  await details.click()
  await expect(part('Chapter pages')).toContainText('Last worked just now')
  await expect(part('Search')).toContainText('Not checked')
  await settings.getByRole('button', { name: 'Try again now' }).click()
  await expect(part('Search')).not.toContainText('Not checked')
  expect(s.unmocked).toEqual([])
})

test('manage sources, Sites: status text, On rollback, the Fast sentence once, Adult only in Details', async ({ page }) => {
  const s = await mockSources(page)
  // Opening Details polls the site's tier-test job; nothing has run.
  await page.route(/\/api\/sources\/jobs\/sources_tiertest_alpha\/result$/, (route) =>
    route.fulfill({ contentType: 'application/json', body: JSON.stringify({ job_id: '', status: 'idle', progress: 0, message: '', result: null }) }))
  let enabledStatus = 500
  await page.route(/\/api\/sources\/alpha\/enabled$/, (route) => {
    s.calls.push({ method: 'POST', path: '/api/sources/alpha/enabled', body: route.request().postDataJSON() })
    return route.fulfill({ status: enabledStatus, contentType: 'application/json', body: JSON.stringify({ error: { code: 'internal_error', message: 'boom' } }) })
  })
  const manage = await openManage(page)
  await expect(page.getByTestId('sources-summary')).toHaveText('3 sources on · 2 searchable · 1 paused · 3–8 s gap · cache: Keep originals')
  const table = manage
  await expect(table.locator('.pill', { hasText: /^Working$/ })).toBeVisible()
  await expect(table.locator('.pill', { hasText: /^Slow$/ })).toBeVisible()
  await expect(table.locator('.pill', { hasText: /^Paused$/ })).toBeVisible()
  // All three adapters are listed, each with a Rules select and a Details button.
  await expect(table.locator('ul.source-cards > li:not([data-testid="extension-site-row"])')).toHaveCount(3)
  await expect(table.getByTestId('extension-site-row')).toHaveCount(2)
  await expect(table.getByRole('button', { name: /^Details: / })).toHaveCount(3)

  // The Fast sentence is said once, above the table, and not on each unvetted row.
  await expect(manage.getByText("Fast is only available for sites whose rules we've checked.")).toHaveCount(1)
  await expect(manage.getByText(/Fast is off/)).toHaveCount(0)

  // Adult works and Sign-in are behind Details; the row only says "Signed in".
  await expect(manage.getByRole('switch', { name: 'Adult works' })).toHaveCount(0)
  await expect(table.locator('ul.source-cards > li', { hasText: 'Beta Novels' })).toContainText('Signed in')
  await table.getByRole('button', { name: 'Details: Alpha Comics' }).click()
  await expect(manage.getByRole('switch', { name: 'Adult works' })).toBeVisible()
  await table.getByRole('button', { name: 'Details: Alpha Comics' }).click()

  // On: optimistic, rolled back on a 500.
  const on = manage.getByRole('switch', { name: 'On: Alpha Comics' })
  await on.click()
  await expect(manage.getByRole('alert')).toBeVisible()
  await expect(on).toBeChecked()
  expect(posted(s, '/api/sources/alpha/enabled')[0].body).toEqual({ enabled: false })
  enabledStatus = 200
  expect(s.unmocked).toEqual([])
})

test('manage sources, Timing & cache: one Save, validation, cache limit, Clear cache', async ({ page }) => {
  const s = await mockSources(page)
  let saveStatus = 422
  await page.route(/\/api\/sources\/settings$/, (route) => {
    if (route.request().method() === 'GET') {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(SETTINGS) })
    }
    s.calls.push({ method: 'POST', path: '/api/sources/settings', body: route.request().postDataJSON() })
    if (saveStatus === 422) {
      return route.fulfill({ status: 422, contentType: 'application/json', body: JSON.stringify({ error: { code: 'invalid_input', message: "pace_min_delay can't be below 3 seconds." } }) })
    }
    return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ...SETTINGS, pace_max_delay: 10 }) })
  })
  await page.route(/\/api\/sources\/cache\/clear$/, (route) => {
    s.calls.push({ method: 'POST', path: '/api/sources/cache/clear', body: route.request().postDataJSON() })
    return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ entries: 0, bytes: 0 }) })
  })

  const manage = await openManage(page)
  // One tab level through the shared Tabs: the Sources tabs, none inside Manage sources.
  await expect(page.getByRole('tab')).toHaveCount(2)
  await expect(manage.getByRole('tab')).toHaveCount(0)

  // The Pacing card is closed the first time (only All sites starts open), with one summary row; the rest is behind Advanced timing.
  await manage.locator('summary', { hasText: 'Pacing' }).click()
  await expect(manage.getByTestId('pacing-summary')).toHaveText('3–8 s gap · 1 at a time · 3 retries · breaks every 8–20')
  const gapTo = manage.getByLabel('Wait between requests, to (s)')
  await expect(gapTo).toBeHidden()
  await manage.getByText('Advanced timing').click()
  await expect(gapTo).toBeVisible()
  // Every pacing field is reachable here, in its group.
  for (const name of [
    'Wait between requests, from (s)', 'Wait between requests, to (s)', 'Pages at a time', 'Retry attempts',
    'Rest after every (requests)', 'Rest after up to (requests)', 'Rest length, from (s)', 'Rest length, to (s)',
  ]) {
    await expect(manage.getByRole('spinbutton', { name })).toBeVisible()
  }

  // There is no Save button: a number box saves when it loses focus, and a pair that does not make sense saves nothing.
  await expect(manage.getByRole('button', { name: 'Save settings' })).toHaveCount(0)
  await gapTo.fill('2')
  await gapTo.blur()
  await expect(manage.getByText('Must be at least the min.')).toBeVisible()
  await expect(manage.getByText('Fix the values marked in Advanced timing first.')).toBeVisible()
  expect(posted(s, '/api/sources/settings')).toHaveLength(0)
  await gapTo.fill('10')
  await gapTo.blur()
  await expect(manage.getByText("pace_min_delay can't be below 3 seconds.")).toBeVisible()
  expect(posted(s, '/api/sources/settings')[0].body).toEqual({ pace_max_delay: 10 })
  saveStatus = 200
  await gapTo.focus()
  await gapTo.blur()
  await expect(manage.getByText('Saved.')).toBeVisible()

  // Saved pages: mode, size limit (whole MB, 0 = no limit) and Clear cache, in a closed card.
  await manage.locator('summary', { hasText: 'Saved pages' }).click()
  const limit = manage.getByRole('spinbutton', { name: 'Saved pages limit (MB)' })
  await expect(limit).toHaveValue('0')
  await limit.fill('500')
  await limit.blur()
  await expect.poll(() => posted(s, '/api/sources/settings').at(-1)?.body).toEqual({ cache_max_mb: 500 })

  // Clear cache: two presses, then the line updates.
  await expect(manage.getByText('Saved pages: 120 items · 45.2 MB')).toBeVisible()
  await manage.getByRole('button', { name: 'Clear cache saved pages' }).click()
  expect(posted(s, '/api/sources/cache/clear')).toHaveLength(0)
  await manage.getByRole('button', { name: 'Confirm clear saved pages' }).click()
  await expect(manage.getByText('Saved pages: empty')).toBeVisible()
  expect(posted(s, '/api/sources/cache/clear')[0].body).toEqual({ confirm: true })

  // The demo-source and diagnostics switches belong to Developer Mode; auto-import is on the New chapters card.
  await expect(manage.getByRole('switch', { name: 'Show demo source' })).toHaveCount(0)
  await expect(manage.getByRole('switch', { name: 'Extraction diagnostics' })).toHaveCount(0)
  await expect(manage.getByRole('switch', { name: 'Auto-import new chapters' })).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})

test('Updates: auto-import and the check interval sit in the Updates settings and apply on their own', async ({ page }) => {
  const tracked = [{ source: 'alpha', series_id: 'a0', title: 'Heaven Book 1', url: '', drama_id: null, last_checked: null, last_check_error: null }]
  const s = await mockSources(page, { tracked })
  let current = { ...SETTINGS }
  await page.route(/\/api\/sources\/settings$/, (route) => {
    if (route.request().method() === 'GET') return route.fulfill({ contentType: 'application/json', body: JSON.stringify(current) })
    const body = route.request().postDataJSON()
    s.calls.push({ method: 'POST', path: '/api/sources/settings', body })
    current = { ...current, ...body }
    return route.fulfill({ contentType: 'application/json', body: JSON.stringify(current) })
  })
  await page.goto('/#/updates')
  await page.getByText('Update settings', { exact: true }).click()
  const box = page.getByRole('main')
  const auto = box.getByRole('switch', { name: 'Auto-import new chapters' })
  await expect(auto).not.toBeChecked()
  await auto.click()
  await expect(auto).toBeChecked()
  expect(posted(s, '/api/sources/settings')[0].body).toEqual({ auto_queue_new_chapters: true })

  const hours = box.getByRole('spinbutton', { name: 'Check tracked series every (h)' })
  await expect(hours).toHaveValue('24')
  await hours.fill('200')
  await hours.press('Enter')
  await expect(box.getByText('Must be between 0 and 168.')).toBeVisible()
  expect(posted(s, '/api/sources/settings')).toHaveLength(1)
  await hours.fill('12')
  await hours.press('Enter')
  await expect.poll(() => posted(s, '/api/sources/settings').at(-1)?.body).toEqual({ check_interval_hours: 12 })
  // Nothing about Sources settings is left on this page: the link on Find leads to the rest.
  await expect(page.getByRole('region', { name: 'Source settings' })).toHaveCount(0)
  await page.goto('/#/sources')
  await expect(page.getByRole('link', { name: 'Sites' })).toHaveAttribute('href', '#/sources?tab=manage')
  expect(s.unmocked).toEqual([])
})

test('manage sources, Timing & cache: Developer Mode shows the demo and diagnostics switches', async ({ page }) => {
  const s = await mockSources(page)
  await enableDeveloperMode(page)
  const manage = await openManage(page, 'timing')
  await manage.getByText('Developer options').click()
  await expect(manage.getByRole('switch', { name: 'Show demo source' })).toBeVisible()
  await expect(manage.getByRole('switch', { name: 'Extraction diagnostics' })).toBeVisible()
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

test('browse an English site: the heart tracks the series for the Tracked series page and makes no title', async ({ page }) => {
  const s = await mockSources(page)
  const sites = (await import('./sourcesMocks')).SOURCES.map((x) => (x.name === 'alpha' ? { ...x, languages: ['en'], supports: { ...x.supports, popular: true } } : x))
  await page.route(/\/api\/sources(\?.*)?$/, (route) => json(route, sites))
  await page.route(/\/api\/sources\/alpha\/browse$/, (route) => json(route, { job_id: 'sources_browse' }))
  await page.route(/\/api\/sources\/jobs\/sources_browse\/result$/, (route) => json(route, {
    job_id: 'sources_browse', status: 'done', progress: 1, message: null,
    result: { kind: 'browse', source: 'alpha', list: 'popular', page: 1, entries: [{ source: 'alpha', series_id: 'p1', title: 'Popular 1', url: 'https://alpha.example/p', cover_url: '' }], has_more: false, errors: [] },
  }))
  const made: unknown[] = []
  const followed: unknown[] = []
  await page.route('**/api/dramas', (r) => { if (r.request().method() === 'POST') made.push(r.request().postDataJSON()); return r.fulfill({ status: 201, json: { id: 77 } }) })
  await page.route('**/api/sources/tracked', (r) => {
    if (r.request().method() !== 'POST') return r.fallback()
    followed.push(r.request().postDataJSON())
    return r.fulfill({ json: [] })
  })
  await page.goto('/#/sources')
  const panel = page.getByRole('region', { name: 'Browse a site' })
  await panel.getByRole('button', { name: 'Alpha Comics', exact: true }).click()
  await panel.getByRole('button', { name: 'Track: Popular 1' }).click()
  await expect(panel.getByLabel('In Tracked series')).toBeVisible()
  expect(made).toEqual([])
  expect(followed).toEqual([{ source: 'alpha', series_id: 'p1', tracked: true }])
  expect(s.unmocked).toEqual([])
})

for (const style of ['frost', 'soft'] as const) {
  test(`with Larger text, the ${style} search hint is never cut beside the docked menu`, async ({ page }) => {
    await page.addInitScript((chosen) => {
      localStorage.setItem('baihe.navDock', 'docked')
      localStorage.setItem('baihe.textSize', 'larger')
      localStorage.setItem('baihe.style', chosen)
    }, style)
    await mockSources(page)
    await page.goto('/#/sources')
    const box = page.getByRole('searchbox', { name: 'Search sources' })
    await expect(box).toBeVisible()
    for (const width of [650, 700, 760, 800, 801, 900]) {
      await page.setViewportSize({ width, height: 800 })
      expect(await placeholderSpare(box), `${width}px`).toBeGreaterThanOrEqual(0)
    }
  })
}
