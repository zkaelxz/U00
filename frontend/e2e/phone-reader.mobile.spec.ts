import { expect, test, type Page } from '@playwright/test'

import { mockAppShell } from './mockHelpers'

// A title on a phone-only site, read on the phone: the app's bridge is faked, so the lists and pictures are made up.

const SERIES = 'https://a.example/s/owl'
const SITE = { id: 4, name: 'Site A', url: 'https://a.example/list', popular_url: 'https://a.example/list', latest_url: '', lang: 'en' }
const chapter = (n: number) => ({ url: `https://a.example/s/owl/${n}`, title: `Ch. ${n}` })
const PAGE = '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="900"><rect width="400" height="900" fill="#888"/></svg>'

/** The kept list has chapters 1 and 2, both read; the site now has more. */
async function openOwl(page: Page, count = 3) {
  await mockAppShell(page)
  await page.route((u) => u.pathname === '/api/sources/phone-sites', (route) => route.fulfill({ json: [SITE] }))
  const synced: { payload: string }[] = []
  await page.route((u) => u.pathname === '/api/sources/phone-sync', (route) => {
    synced.push(...(route.request().postDataJSON() as { rows: { payload: string }[] }).rows)
    return route.fulfill({ json: { rows: [], seq: 1, reset: false } })
  })
  const pictures: (() => void)[] = []
  await page.route('**/phone-page/**', async (route) => {
    await new Promise<void>((go) => { pictures.push(go) })
    await route.fulfill({ contentType: 'image/svg+xml', body: PAGE })
  })
  await page.addInitScript(({ series, site, old, now }) => {
    const w = window as unknown as Record<string, (id: string, json: string) => void>
    const answers = window as unknown as { listNow: () => void }
    Object.assign(window, {
      __baiheSaveKey: 'k',
      BaiheShell: {
        fetchList: () => {},
        fetchSeries: (_key: string, id: string) => {
          answers.listNow = () => w.__baiheSeriesDone(id, JSON.stringify({ title: 'Owl Tales', total: now.length, chapters: now }))
        },
        fetchChapter: (_key: string, id: string) => { w.__baiheChapterDone(id, JSON.stringify({ count: 2, complete: true })) },
      },
    })
    if (localStorage.getItem('baihe.pref.browse.phoneTracked')) return
    localStorage.setItem('baihe.pref.browse.phoneTracked', JSON.stringify([{ url: series, title: 'Owl Tales', cover: '', known: 2, lastRead: old[1].url, at: 5, site }]))
    localStorage.setItem('baihe.pref.browse.phoneReads', JSON.stringify({ [series]: { read: Object.fromEntries(old.map((c) => [c.url, 5])), last: old[1].url, lastAt: 5 } }))
  }, { series: SERIES, site: SITE, old: [chapter(2), chapter(1)], now: Array.from({ length: count }, (_, i) => chapter(count - i)) })
  await page.goto('/#/following')
  await page.evaluate(({ url, chapters }) => new Promise<void>((done) => {
    const req = indexedDB.open('baihe.phoneSeries', 1)
    req.onupgradeneeded = () => { req.result.createObjectStore('series', { keyPath: 'url' }) }
    req.onsuccess = () => {
      const tx = req.result.transaction('series', 'readwrite')
      tx.objectStore('series').put({ url, at: Date.now(), series: { title: 'Owl Tales', cover: '', summary: '', total: 2, chapters: chapters.map((c) => ({ ...c, badge: '' })) } })
      tx.oncomplete = () => { req.result.close(); done() }
    }
  }), { url: SERIES, chapters: [chapter(2), chapter(1)] })
  return { pictures, synced, listNow: () => page.evaluate(() => (window as unknown as { listNow: () => void }).listNow()) }
}

const isRead = (page: Page, n: number) => page.evaluate(({ series, url }) => {
  const all = JSON.parse(localStorage.getItem('baihe.pref.browse.phoneReads') ?? '{}') as Record<string, { read: Record<string, number> }>
  return url in all[series].read
}, { series: SERIES, url: chapter(n).url })

test('Continue opens a chapter released since, it counts as read only at its end, and the PC hears of it', async ({ page }) => {
  const { pictures, synced, listNow } = await openOwl(page)
  await page.getByRole('button', { name: /Resume Owl Tales|Continue Owl Tales/ }).click()
  await expect(page.getByTestId('phone-chapters').getByRole('listitem')).toHaveCount(2)
  await listNow()
  await expect(page.getByRole('heading', { name: 'Ch. 3' })).toBeVisible()

  await expect.poll(() => pictures.length).toBeGreaterThan(0)
  await expect(page.getByTestId('phone-end')).not.toBeInViewport()
  expect(await isRead(page, 3)).toBe(false)
  await page.getByTestId('phone-end').scrollIntoViewIfNeeded()
  await expect.poll(() => pictures.length).toBe(2)
  expect(await isRead(page, 3)).toBe(false)

  for (const go of pictures) go()
  await expect(page.getByAltText('Page 2')).toHaveJSProperty('complete', true)
  await expect(async () => {
    await page.getByTestId('phone-end').scrollIntoViewIfNeeded()
    expect(await isRead(page, 3)).toBe(true)
  }).toPass()

  await page.goto('/#/library')
  await expect.poll(() => (JSON.parse(synced.at(-1)?.payload ?? '{}') as { read?: object }).read).toHaveProperty(['/s/owl/3'])
})

test('A chapter opened from the kept list stays open when the refreshed list has newer ones above it', async ({ page }) => {
  const { listNow } = await openOwl(page)
  await page.getByText('Owl Tales').first().click()
  await page.getByRole('button', { name: 'Ch. 1 ✓ read' }).click()
  await expect(page.getByRole('heading', { name: 'Ch. 1' })).toBeVisible()
  await listNow()
  await expect(page.getByRole('button', { name: 'Next chapter' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Ch. 1' })).toBeVisible()
})

test('Resume floats above the menu bar while the list is long', async ({ page }) => {
  const { listNow } = await openOwl(page, 40)
  await page.getByText('Owl Tales').first().click()
  await listNow()
  await expect(page.getByTestId('phone-chapters').getByRole('listitem')).toHaveCount(40)
  const resume = page.getByRole('button', { name: 'Resume' })
  const box = (await resume.boundingBox())!
  const menu = (await page.locator('.phone-bar').boundingBox())!
  expect(box.y + box.height).toBeLessThanOrEqual(menu.y)
  expect(box.y + box.height).toBeGreaterThan(menu.y - 40)
  await resume.click()
  await expect(page.getByRole('heading', { name: 'Ch. 3', exact: true })).toBeVisible()
})

test('The chapter menu stays on its chapter when the refreshed list arrives', async ({ page }) => {
  const { listNow } = await openOwl(page)
  await page.getByText('Owl Tales').first().click()
  await page.getByRole('button', { name: 'More for Ch. 2' }).click()
  await expect(page.getByRole('dialog', { name: 'Ch. 2' })).toBeVisible()
  await listNow()
  await expect(page.getByText('Ch. 3')).toBeAttached()
  await page.getByRole('dialog', { name: 'Ch. 2' }).getByRole('button', { name: 'Mark as unread' }).click()
  expect(await isRead(page, 2)).toBe(false)
  expect(await isRead(page, 1)).toBe(true)
})
