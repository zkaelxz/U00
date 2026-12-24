import { expect, test } from '@playwright/test'

import { json } from './mockHelpers'
import { mockSources, SOURCES } from './sourcesMocks'

// The Following page: English series that are only followed (no Library title), with the reader's place and unread count.

const ENGLISH = { ...SOURCES[0], name: 'eng', display_name: 'Eng Comics', languages: ['en'] }
const NOW = Date.now() / 1000

test('Following lists followed English series with where you stopped and how many are new', async ({ page }) => {
  const s = await mockSources(page, {
    tracked: [
      { source: 'eng', series_id: 'e1', title: 'Moon Garden', url: '', drama_id: null, last_checked: 1, last_check_error: null, save_cbz: false },
      { source: 'alpha', series_id: 'a0', title: 'Raw Title', url: '', drama_id: null, last_checked: 1, last_check_error: null, save_cbz: false },
      { source: 'eng', series_id: 'e2', title: 'In Library Already', url: '', drama_id: 5, last_checked: 1, last_check_error: null, save_cbz: false },
    ],
    notifications: [{ id: 1, source: 'eng', series_id: 'e1', chapter_id: 'c3', title: 'Moon Garden', created_at: NOW, dismissed: false }],
  })
  await page.route('**/api/sources', (route) => (route.request().method() === 'GET' ? json(route, [ENGLISH, ...SOURCES]) : route.fallback()))
  await page.addInitScript(() => {
    localStorage.setItem('baihe.pref.sources.readList.eng/e1', JSON.stringify([{ id: 'c1', title: 'Chapter 1' }, { id: 'c2', title: 'Chapter 2' }]))
    localStorage.setItem('baihe.pref.sources.lastRead.eng/e1', JSON.stringify({ chapter: 'c2', page: 4 }))
  })
  await page.goto('/#/following')
  const card = page.getByRole('listitem').filter({ hasText: 'Moon Garden' })
  await expect(card).toContainText('Chapter 2 · page 4')
  await expect(card.getByLabel('1 new chapters')).toBeVisible()
  await expect(card.getByRole('link', { name: /^Moon Garden/ })).toHaveAttribute('href', /#\/sources\?source=eng&series=e1/)
  await expect(card.getByRole('link', { name: 'Move Moon Garden' })).toHaveAttribute('href', '#/move-series?source=eng&series=e1')
  await expect(page.getByText('Raw Title')).toHaveCount(0)
  await expect(page.getByText('In Library Already')).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})

test('Untrack on a long title stacks its two buttons instead of squeezing them', async ({ page }) => {
  const title = 'The Exceedingly Long Adventures of the Moonlit Garden Keeper'
  await mockSources(page, { tracked: [title, 'Salt Road', 'Paper Lanterns', 'Owl Tales'].map((name, i) => ({ source: 'eng', series_id: `e${i}`, title: name, url: '', drama_id: null, last_checked: 1, last_check_error: null, save_cbz: false })) })
  await page.route('**/api/sources', (route) => (route.request().method() === 'GET' ? json(route, [ENGLISH, ...SOURCES]) : route.fallback()))
  for (const width of [1280, 700, 390]) {
    await page.setViewportSize({ width, height: 844 })
    await page.goto('/#/following')
    await page.reload()
    await page.getByRole('button', { name: `Untrack ${title}` }).click()
    const confirm = await page.getByRole('button', { name: `Confirm untrack ${title}` }).boundingBox()
    const cancel = await page.getByRole('button', { name: 'Cancel', exact: true }).boundingBox()
    expect(cancel!.y, `${width}: Cancel sits under the long label`).toBeGreaterThanOrEqual(confirm!.y + confirm!.height)
    expect(cancel!.width, `${width}: Cancel keeps its label on one line`).toBeGreaterThan(cancel!.height)
    expect(confirm!.height, `${width}: the label wraps by word, not by letter`).toBeLessThan(300)
  }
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
      { source: 'eng', series_id: 'e1', title: 'Salt Road', url: '', drama_id: null, last_checked: 1, last_check_error: null, save_cbz: false },
      { source: 'eng', series_id: 'e2', title: 'Moon Garden', url: '', drama_id: null, last_checked: 1, last_check_error: null, save_cbz: false },
    ],
    notifications: [{ id: 1, source: 'eng', series_id: 'e1', chapter_id: 'c3', title: 'Salt Road', created_at: NOW, dismissed: false }],
  })
  await page.route('**/api/sources', (route) => (route.request().method() === 'GET' ? json(route, [ENGLISH, ...SOURCES]) : route.fallback()))
  await page.goto('/#/following')
  const cards = page.getByRole('list', { name: 'Tracked series' }).getByRole('listitem')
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
