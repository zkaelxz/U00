import { expect, test } from '@playwright/test'

import { hitHeight, installHitArea } from './hitArea'
import { json } from './mockHelpers'
import { mockAccess } from './sourcesAccessMocks'
import { mockSources, posted, SOURCES } from './sourcesMocks'

// The Tracked series page: every tracked series in its group, and what its Options sheet changes.

const ENGLISH = { ...SOURCES[0], name: 'mangak', display_name: 'MangaK', languages: ['en'] }
const NOW = Date.now() / 1000
const series = (source: string, series_id: string, title: string, over: object = {}) => ({
  source, series_id, title, url: '', drama_id: null, last_checked: NOW - 7200, next_check_at: null, last_check_error: null, save_cbz: false, auto_import: null, extension_only: false, site_trouble: null, silent_since: null, ...over,
})

test('every tracked series is in its group, and its Options change where its chapters go, save them and stop tracking it', async ({ page }) => {
  const s = await mockSources(page, {
    tracked: [
      series('mangak', 'e1', 'Moon Garden', { next_check_at: NOW + 3 * 86400 }),
      series('alpha', 'a0', 'Salt Road', { last_check_error: 'Timed out.' }),
      series('beta', 'b0', 'Heaven Book 1', { drama_id: 11 }),
    ],
    notifications: [{ id: 1, source: 'mangak', series_id: 'e1', chapter_id: 'c3', title: 'Moon Garden', created_at: NOW, dismissed: false }],
  })
  await mockAccess(page, s)
  await page.route('**/api/sources', (route) => (route.request().method() === 'GET' ? json(route, [ENGLISH, ...SOURCES]) : route.fallback()))
  await page.route(/\/api\/sources\/tracked\/save-cbz$/, (route) => {
    const body = route.request().postDataJSON() as { series_id: string; save_cbz: boolean }
    s.calls.push({ method: 'POST', path: '/api/sources/tracked/save-cbz', body })
    s.tracked = (s.tracked as { series_id: string }[]).map((t) => (t.series_id === body.series_id ? { ...t, save_cbz: body.save_cbz } : t))
    return json(route, s.tracked)
  })
  await page.route(/\/api\/sources\/tracked$/, (route) => {
    if (route.request().method() === 'GET') return route.fallback()
    const body = route.request().postDataJSON() as { series_id: string }
    s.calls.push({ method: 'POST', path: '/api/sources/tracked', body })
    s.tracked = (s.tracked as { series_id: string }[]).filter((t) => t.series_id !== body.series_id)
    return json(route, s.tracked)
  })
  await page.addInitScript(() => {
    localStorage.setItem('baihe.pref.sources.readList.mangak/e1', JSON.stringify([{ id: 'c1', title: 'Chapter 1' }, { id: 'c2', title: 'Chapter 2' }]))
    localStorage.setItem('baihe.pref.sources.lastRead.mangak/e1', JSON.stringify({ chapter: 'c2', page: 4 }))
  })
  await page.goto('/#/following')
  const groups = page.getByRole('main').getByRole('heading', { level: 2 })
  await expect(page.getByText('3 series · 1 with new chapters', { exact: true })).toBeVisible()
  await expect(groups).toHaveText(['Linked to your Library', 'Online only'])
  const linked = page.getByRole('list', { name: 'Linked to your Library' }).getByRole('listitem')
  const online = page.getByRole('list', { name: 'Online only' }).getByRole('listitem')
  await expect(linked).toHaveText([/Heaven Book 1.*Beta Novels.*Not downloading/])
  await expect(online).toHaveText([/Moon Garden.*MangaK.*Not in your Library.*Chapter 2 · page 4/, /Salt Road.*Alpha Comics.*Not in your Library/])

  // The card, then Continue, then Options. Only the series read here has a place to continue from.
  const moon = online.filter({ hasText: 'Moon Garden' })
  await expect(moon.getByLabel('1 new chapter', { exact: true })).toBeVisible()
  await expect(moon.getByRole('link', { name: /^Moon Garden/ })).toHaveAttribute('href', /#\/sources\?source=mangak&series=e1/)
  await expect(moon.getByRole('link', { name: 'Continue Moon Garden' })).toHaveAttribute('href', '#/online/mangak/e1/c2?page=4')
  await expect(page.getByRole('link', { name: /^Continue/ })).toHaveCount(1)
  await moon.getByRole('link', { name: /^Moon Garden/ }).focus()
  await page.keyboard.press('Tab')
  await expect(moon.getByRole('link', { name: 'Continue Moon Garden' })).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(moon.getByRole('button', { name: 'Options for Moon Garden' })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('dialog', { name: 'Moon Garden' }).getByText('Checked 2 h ago · next check in 3 d')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(moon.getByRole('button', { name: 'Options for Moon Garden' })).toBeFocused()

  // Where new chapters go: a novel site offers novels only. Without a title the series changes group, and Options is still where the focus returns.
  await page.getByRole('button', { name: 'Options for Heaven Book 1' }).click()
  const heaven = page.getByRole('dialog', { name: 'Heaven Book 1' })
  await expect(heaven.getByRole('link', { name: 'Open title' })).toHaveAttribute('href', '#/drama/11')
  await expect(heaven.getByRole('switch')).toHaveCount(0)
  const into = heaven.getByRole('combobox', { name: 'Auto-import into' })
  await expect(into.locator('option')).toHaveText(['None', 'Heaven Novel'])
  await into.selectOption({ label: 'None' })
  await expect(heaven.getByRole('link', { name: 'Open title' })).toHaveCount(0)
  await into.selectOption({ label: 'Heaven Novel' })
  await expect(into).toHaveValue('11')
  expect(posted(s, '/api/sources/tracked/drama').map((c) => c.body)).toEqual([null, 11].map((drama_id) => ({ source: 'beta', series_id: 'b0', drama_id })))
  await into.selectOption({ label: 'None' })
  await expect(into).toHaveValue('')
  await heaven.getByRole('button', { name: 'Close' }).click()
  await expect(online.getByRole('button', { name: 'Options for Heaven Book 1' })).toBeFocused()
  await expect(groups).toHaveText(['Online only'])

  // Saving as CBZ, for a comic site.
  await page.getByRole('button', { name: 'Options for Salt Road' }).click()
  const salt = page.getByRole('dialog', { name: 'Salt Road' })
  await expect(salt.getByText('Last check failed: Timed out.')).toBeVisible()
  const cbz = salt.getByRole('switch', { name: 'Save new chapters as CBZ' })
  await cbz.click()
  await expect(cbz).toBeChecked()
  expect(posted(s, '/api/sources/tracked/save-cbz')[0].body).toEqual({ source: 'alpha', series_id: 'a0', save_cbz: true })
  await expect(online.filter({ hasText: 'Salt Road' })).toContainText('Not in your Library · Saves CBZ')

  // Untrack asks first; then the focus moves on and the page says what happened.
  await salt.getByRole('button', { name: 'Untrack Salt Road' }).click()
  expect(posted(s, '/api/sources/tracked')).toHaveLength(0)
  await salt.getByRole('button', { name: 'Confirm untrack Salt Road' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Stopped tracking Salt Road.' })).toBeVisible()
  await expect(online.getByRole('link', { name: /^Heaven Book 1/ })).toBeFocused()
  await expect(online).toHaveCount(2)
  expect(posted(s, '/api/sources/tracked')[0].body).toEqual({ source: 'alpha', series_id: 'a0', tracked: false })
  expect(s.unmocked).toEqual([])
})

test('a list that fails to load says what is missing, and Retry brings it back', async ({ page }) => {
  const s = await mockSources(page, { tracked: [series('alpha', 'a0', 'Salt Road')], trackedFail: true })
  const fail = { error: { code: 'internal', message: 'Something went wrong.' } }
  let up = false
  await page.route(/\/api\/sources\/notifications(\?.*)?$/, (route) => (up ? route.fallback() : json(route, fail, 500)))
  await page.route(/\/api\/library\/dramas(\?.*)?$/, (route) => json(route, fail, 500))
  await page.goto('/#/following')
  const alert = page.getByRole('main').getByRole('alert')
  await expect(alert).toContainText('Could not load')
  await expect(page.getByTestId('following-empty')).toHaveCount(0)

  // The series without their counts: the page says so instead of "0 with new chapters".
  s.trackedFail = false
  await alert.getByRole('button', { name: 'Retry' }).click()
  await expect(page.getByRole('link', { name: /^Salt Road/ })).toBeVisible()
  await expect(alert).toContainText("New-chapter counts couldn't be loaded.")
  await expect(page.getByText('1 series', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Options for Salt Road' }).click()
  const sheet = page.getByRole('dialog', { name: 'Salt Road' })
  await expect(sheet.getByText("Couldn't load your titles.")).toBeVisible()
  await expect(sheet.getByRole('combobox', { name: 'Auto-import into' })).toBeDisabled()
  await sheet.getByRole('button', { name: 'Close' }).click()
  up = true
  await alert.getByRole('button', { name: 'Retry' }).click()
  await expect(page.getByText('1 series · 0 with new chapters', { exact: true })).toBeVisible()
  await expect(alert).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})

test('Online holds Browse, Tracked series, Updates and Recently read behind one switch, in that order, and the old links still land on them', async ({ page }) => {
  const s = await mockSources(page)
  await page.goto('/#/following')
  const online = page.getByRole('navigation', { name: 'Online sections' })
  await expect(online.getByRole('link')).toHaveText(['Browse', 'Tracked series', 'Updates', 'Recently read'])
  await expect(online.getByRole('link', { name: 'Tracked series' })).toHaveAttribute('aria-current', 'page')
  await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Online', exact: true })).toHaveAttribute('aria-current', 'page')
  await online.getByRole('link', { name: 'Browse' }).click()
  await expect(page).toHaveURL(/#\/sources$/)
  await expect(page.getByRole('navigation', { name: 'Online sections' }).getByRole('link', { name: 'Browse' })).toHaveAttribute('aria-current', 'page')
  await page.getByRole('navigation', { name: 'Online sections' }).getByRole('link', { name: 'Tracked series' }).click()
  await expect(page).toHaveURL(/#\/following$/)
  await page.getByRole('navigation', { name: 'Online sections' }).getByRole('link', { name: 'Recently read' }).click()
  await expect(page).toHaveURL(/#\/online-history$/)
  await expect(page.getByTestId('online-history-empty')).toBeVisible()
  expect(s.unmocked).toEqual([])
})

test('Following has Search and a Filter / Sort / Display sheet that is remembered', async ({ page }) => {
  await mockSources(page, {
    tracked: [
      series('alpha', 'e1', 'Salt Road'),
      series('alpha', 'e2', 'Moon Garden'),
    ],
    notifications: [{ id: 1, source: 'alpha', series_id: 'e1', chapter_id: 'c3', title: 'Salt Road', created_at: NOW, dismissed: false }],
  })
  await page.goto('/#/following')
  const cards = page.getByRole('list', { name: 'Online only' }).getByRole('listitem')
  await expect(cards).toHaveText([/Salt Road/, /Moon Garden/])

  await page.getByRole('button', { name: 'Filter, sort and display' }).click()
  const sheet = page.getByRole('dialog', { name: 'Tracked series view' })
  await sheet.getByRole('tab', { name: 'Sort' }).click()
  await sheet.getByRole('button', { name: 'Alphabetically' }).click()
  await sheet.getByRole('button', { name: 'Close' }).click()
  await expect(cards).toHaveText([/Moon Garden/, /Salt Road/])
  await page.reload()
  await expect(cards).toHaveText([/Moon Garden/, /Salt Road/])

  await page.getByRole('main').getByRole('button', { name: 'Search', exact: true }).click()
  await page.getByRole('searchbox', { name: 'Search tracked series' }).fill('salt')
  await expect(cards).toHaveText([/Salt Road/])
  await page.getByRole('searchbox', { name: 'Search tracked series' }).fill('zzz')
  await expect(page.getByTestId('following-nothing')).toBeVisible()
})

test.describe('on a phone', () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true })

  test('Untrack with a 60-character title keeps Cancel on one line beside the long confirm button', async ({ page }) => {
    const title = 'The Exceedingly Long Adventures of the Moonlit Garden Keeper'
    await installHitArea(page)
    const s = await mockSources(page, { tracked: [series('alpha', 'a0', title)] })
    await mockAccess(page, s)
    await page.goto('/#/following')
    await page.getByRole('button', { name: `Options for ${title}` }).click()
    await page.getByRole('button', { name: `Untrack ${title}` }).click()
    const cancel = page.getByRole('button', { name: 'Cancel', exact: true })
    await expect(cancel).toBeInViewport({ ratio: 1 })
    expect((await cancel.boundingBox())!.height).toBe(32)
    for (const button of [page.getByRole('button', { name: `Confirm untrack ${title}` }), cancel]) expect(await hitHeight(button)).toBeGreaterThanOrEqual(44)
    expect(s.unmocked).toEqual([])
  })
})
