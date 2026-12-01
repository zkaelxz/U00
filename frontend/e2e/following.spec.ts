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
  await expect(card.getByRole('link', { name: /Moon Garden/ })).toHaveAttribute('href', /#\/sources\?source=eng&series=e1/)
  await expect(page.getByText('Raw Title')).toHaveCount(0)
  await expect(page.getByText('In Library Already')).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})
