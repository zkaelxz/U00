import { expect, test, type Locator } from '@playwright/test'

import { hitHeight, installHitArea } from './hitArea'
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

test.describe('Untrack with a 60-character title', () => {
  // A browser that never chose starts with the labelled rail, which leaves the narrowest cards.
  test.use({ storageState: { cookies: [], origins: [] } })
  const LONG = 'The Exceedingly Long Adventures of the Moonlit Garden Keeper'

  const brokenWords = (button: Locator) => button.evaluate((el) => {
    const label = el.firstChild as Text
    return [...label.data.matchAll(/\S+/g)].filter((m) => {
      const word = document.createRange()
      word.setStart(label, m.index)
      word.setEnd(label, m.index + m[0].length)
      return word.getClientRects().length > 1
    }).map((m) => m[0])
  })

  for (const { width, height, phone } of [
    { width: 1280, height: 720, phone: false },
    { width: 700, height: 800, phone: false },
    { width: 390, height: 844, phone: true },
  ]) {
    test.describe(`${width}px wide`, () => {
      test.use({ viewport: { width, height }, hasTouch: phone, isMobile: phone })

      test('the second step breaks no word, and Cancel is on screen at its normal size', async ({ page }) => {
        await installHitArea(page)
        const s = await mockSources(page, {
          tracked: [{ source: 'eng', series_id: 'e1', title: LONG, url: '', drama_id: null, last_checked: 1, last_check_error: null, save_cbz: false }],
        })
        await page.route('**/api/sources', (route) => (route.request().method() === 'GET' ? json(route, [ENGLISH, ...SOURCES]) : route.fallback()))
        await page.goto('/#/following')
        await page.getByRole('button', { name: `Untrack ${LONG}` }).click()
        const confirm = page.getByRole('button', { name: `Confirm untrack ${LONG}` })
        const cancel = page.getByRole('button', { name: 'Cancel', exact: true })
        expect(await brokenWords(confirm)).toEqual([])
        expect((await cancel.boundingBox())!.height).toBe(32)
        // Hit-tested where it lies: a phone's menu bar covers the bottom of the window.
        await expect.poll(() => cancel.evaluate((el) => {
          const { left, width, top, bottom } = el.getBoundingClientRect()
          return [top + 1, bottom - 1].every((y) => el.contains(document.elementFromPoint(left + width / 2, y)))
        })).toBe(true)
        if (phone) for (const button of [confirm, cancel]) expect(await hitHeight(button)).toBeGreaterThanOrEqual(44)
        expect(s.unmocked).toEqual([])
      })
    })
  }
})
