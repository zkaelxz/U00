import { expect, test } from '@playwright/test'

import { json } from './mockHelpers'
import { browseBox, mockSources, posted, searchResult } from './sourcesMocks'

// Updates, History and the hand-off from Add to Browse, desktop. Every call is mocked, so the shared library is
// left as it was.

const NOW = Date.now() / 1000
const TRACKED = [
  { source: 'alpha', series_id: 'a0', title: 'Heaven Book 1', url: '', drama_id: null, last_checked: 1, last_check_error: null, save_cbz: false },
  { source: 'beta', series_id: 'b0', title: 'Old Book', url: '', drama_id: null, last_checked: 1, next_check_at: NOW + 3 * 86400, last_check_error: null, save_cbz: false },
]
const NOTES = [
  { id: 7, source: 'alpha', series_id: 'a0', chapter_id: 'c125', title: 'Heaven Book 1', created_at: NOW - 60, dismissed: false },
  { id: 8, source: 'beta', series_id: 'b0', chapter_id: 'c9', title: 'Old Book', created_at: NOW - 3 * 86400, dismissed: false },
]

test('Updates: day headings, chips, Dismiss with Undo, and the way to the tracked series', async ({ page }) => {
  const s = await mockSources(page, { tracked: TRACKED, notifications: NOTES })
  await page.route('**/api/live/follows', (route) => json(route, { items: [] }))
  await page.route(/\/api\/sources\/notifications\/7\/(dismiss|restore)$/, (route) => {
    const verb = route.request().url().endsWith('dismiss') ? 'dismiss' : 'restore'
    s.calls.push({ method: 'POST', path: `/api/sources/notifications/7/${verb}`, body: null })
    return json(route, { ...NOTES[0], dismissed: verb === 'dismiss' })
  })
  await page.goto('/#/updates')
  await expect(page.getByRole('heading', { level: 1, name: 'Updates' })).toBeVisible()
  await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Online', exact: true })).toHaveAttribute('aria-current', 'page')
  const heaven = page.getByTestId('update-chapter:alpha:a0')
  await expect(page.getByRole('region', { name: 'Today' }).getByTestId('update-chapter:alpha:a0')).toBeVisible()
  await expect(page.getByRole('region', { name: 'This week' }).getByTestId('update-chapter:beta:b0')).toContainText('+1 new')
  await expect(heaven.getByText('+1 new', { exact: true })).toBeVisible()
  // The title and Read open the series in Browse.
  await expect(heaven.getByRole('link', { name: 'Heaven Book 1', exact: true })).toHaveAttribute('href', /#\/sources\?source=alpha&series=a0/)
  await expect(page.getByText('2 tracked series · 2 with new chapters')).toBeVisible()

  await page.getByRole('button', { name: 'Novels', exact: true }).click()
  await expect(heaven).toHaveCount(0)
  await expect(page.getByTestId('update-chapter:beta:b0')).toBeVisible()
  await page.getByRole('button', { name: 'All', exact: true }).click()

  // A dismissed series has nothing new left, so it moves under Up to date.
  await page.getByRole('button', { name: 'Dismiss Heaven Book 1' }).click()
  await expect(heaven).toHaveCount(0)
  await expect(page.getByRole('region', { name: 'Up to date' }).getByTestId('uptodate-alpha:a0')).toContainText('Not started')
  await expect(page.getByTestId('new-chapters-undo')).toContainText('Dismissed Heaven Book 1.')
  await page.getByTestId('new-chapters-undo').getByRole('button', { name: 'Undo' }).click()
  await expect(heaven).toBeVisible()
  await expect(page.getByRole('region', { name: 'Up to date' })).toHaveCount(0)
  expect(posted(s, '/api/sources/notifications/7/dismiss')).toHaveLength(1)
  expect(posted(s, '/api/sources/notifications/7/restore')).toHaveLength(1)

  await expect(page.getByRole('button', { name: 'Check now' })).toBeVisible()
  await page.getByRole('link', { name: '2 tracked series', exact: true }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Tracked series' })).toBeVisible()
  await expect(page.getByRole('list', { name: 'Online only' }).getByRole('listitem')).toHaveCount(2)
  expect(s.unmocked).toEqual([])
})

test('Updates: with nothing new it says so above Up to date, Resume goes back to the place, and a failed load lists nothing', async ({ page }) => {
  const read = [{ source: 'mangak', series_id: 'm1', title: 'Iron Lotus', url: '', drama_id: null, last_checked: 1, last_check_error: null, save_cbz: false }]
  await page.addInitScript(() => {
    localStorage.setItem('baihe.pref.sources.lastRead.mangak/m1', JSON.stringify({ chapter: 'c12', page: 4 }))
    localStorage.setItem('baihe.pref.sources.readList.mangak/m1', JSON.stringify([{ id: 'c12', title: 'Chapter 12' }]))
  })
  const s = await mockSources(page, { tracked: read, notifications: [] })
  await page.route('**/api/live/follows', (route) => json(route, { items: [] }))
  await page.goto('/#/updates')
  await expect(page.getByTestId('updates-nothing-new')).toBeVisible()
  const row = page.getByRole('region', { name: 'Up to date' }).getByTestId('uptodate-mangak:m1')
  await expect(row).toContainText('Chapter 12 · page 4')
  await expect(row.getByRole('link', { name: 'Resume' })).toHaveAttribute('href', /#\/online\/mangak\/m1\/c12/)

  // Without the new-chapter list nothing can be called up to date.
  await page.route(/\/api\/sources\/notifications(\?.*)?$/, (route) => route.fulfill({ status: 500, body: '{}' }))
  await page.reload()
  await expect(page.getByRole('button', { name: /Retry/ })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Up to date' })).toHaveCount(0)
  await expect(page.getByTestId('updates-nothing-new')).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})

test('History: days, Resume, search, and Clear history on the PC; Library tools only links to it', async ({ page }) => {
  let items = [
    { drama_id: 1, line_idx: 3, percent_complete: 40, accessed_at: new Date().toISOString().slice(0, 19), title_en: 'Grandmaster of Demonic Cultivation', title_zh: null },
    { drama_id: 2, line_idx: 1, percent_complete: 10, accessed_at: '2026-01-05T08:00:00', title_en: 'Heaven Official\'s Blessing', title_zh: null },
  ]
  await page.route('**/api/library/history', (route) => json(route, { items }))
  await page.route('**/api/library/dramas*', (route) => json(route, { count: 2, items: [
    { id: 1, title_en: 'Grandmaster of Demonic Cultivation', title_zh: null, media_type: 'audio_drama', content_mode: null },
    { id: 2, title_en: 'Heaven Official\'s Blessing', title_zh: null, media_type: 'novel', content_mode: null },
  ] }))
  await page.route('**/api/library/history/clear', (route) => {
    items = []
    return json(route, { cleared: 2 })
  })
  await page.goto('/#/history')
  await expect(page.getByRole('heading', { level: 1, name: 'History' })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Today' }).getByText('Grandmaster of Demonic Cultivation')).toBeVisible()
  await expect(page.getByRole('region', { name: 'Earlier' }).getByText("Heaven Official's Blessing")).toBeVisible()
  await expect(page.getByRole('link', { name: 'Listen Grandmaster of Demonic Cultivation' })).toHaveAttribute('href', '#/watch/1')
  await expect(page.getByRole('link', { name: "Read Heaven Official's Blessing" })).toHaveAttribute('href', '#/read/2')
  await page.getByRole('searchbox', { name: 'Search history' }).fill('heaven')
  await expect(page.getByText('Grandmaster of Demonic Cultivation')).toHaveCount(0)
  await page.getByRole('searchbox', { name: 'Search history' }).fill('')

  await page.getByRole('button', { name: 'Clear reading history' }).click()
  await page.getByRole('button', { name: 'Confirm clear reading history' }).click()
  await expect(page.getByTestId('history-empty')).toBeVisible()

  await page.goto('/#/library-tools?tab=activity')
  await expect(page.getByRole('link', { name: 'History', exact: true })).toHaveAttribute('href', '#/history')
  await expect(page.getByRole('region', { name: 'Reading history' })).toHaveCount(0)
})

test('Add hands a typed name to Browse, which fills its box and runs the search', async ({ page }) => {
  const s = await mockSources(page, { searchBody: searchResult(2) })
  await page.goto('/#/make-subtitles')
  await page.getByRole('textbox', { name: 'Paste a link, or type a name to search' }).fill('Heaven')
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await expect(page).toHaveURL(/#\/sources$/)
  await expect(page.getByRole('heading', { level: 1, name: 'Browse' })).toBeVisible()
  await expect(browseBox(page)).toHaveValue('Heaven')
  await expect.poll(() => posted(s, '/api/sources/search')).toHaveLength(1)
  expect(posted(s, '/api/sources/search')[0].body).toMatchObject({ query: 'Heaven' })
  await page.getByRole('button', { name: 'Cancel' }).click()
  await expect(page.getByTestId('search-results')).toBeVisible()
  expect(s.unmocked).toEqual([])
})
