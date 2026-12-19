import { expect, test, type Page } from '@playwright/test'
import { guardWrites } from './mockHelpers'
import { sourceCheckButton } from './reviewToolbar'

// "Check source N" (under More filters ▾, or the Show sheet on a phone) opens the flagged lines; "Merge with
// next" posts the ordinary merge for that line and the one after it. Lines and writes are
// mocked, so the shared library is never touched.

const row = (id: number, zh: string, flagged: boolean) => ({
  id, idx: id - 1, start: id * 2, end: id * 2 + 2, zh, en: '', speaker: null, speaker_manual: false, sfx: false,
  flag: flagged ? 'source_suspect' : null,
  flag_note: flagged ? 'ends mid-phrase; the next line is only “身”' : null, dub_filename: null, lang: null,
})

async function open(page: Page, merges: string[]) {
  let merged = false
  const lines = () => (merged
    ? [row(1, '你好。', false), row(2, '他不甘願的做起身。', false)]
    : [row(1, '你好。', false), row(2, '他不甘願的做起', true), row(3, '身。', false)])
  await guardWrites(page)
  await page.route('**/api/review/dramas/3/lines?*', (route) => {
    const l = lines()
    return route.fulfill({ json: { lines: l, page: 1, page_size: 40, total: l.length, flagged_count: merged ? 0 : 1, untranslated_count: l.length } })
  })
  await page.route('**/api/source-suspect/dramas/3', (route) =>
    route.fulfill({ json: merged ? { count: 0, items: [] } : {
      count: 1, items: [{ line_id: 2, idx: 1, zh: '他不甘願的做起', note: 'ends mid-phrase; the next line is only “身”', next_line_id: 3, next_zh: '身。' }],
    } }))
  await page.route('**/api/source-suspect/dramas/3/check', (route) => route.fulfill({ json: { flagged_count: 0, cleared_count: 1 } }))
  await page.route('**/api/restructure/dramas/3/merge', (route) => {
    merges.push(route.request().postData() ?? '')
    merged = true
    return route.fulfill({ json: { line_ids: [1, 2], lines: [row(2, '他不甘願的做起身。', false)] } })
  })
  await page.goto('/#/drama/3/review')
  await expect(page.locator('.review-line:not(.review-skeleton)')).not.toHaveCount(0)
}

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

for (const [name, size] of [['desktop', { width: 1280, height: 900 }], ['phone', { width: 375, height: 800 }]] as const) {
  test(`${name}: the chip opens the list and Merge with next uses the merge route`, async ({ page }) => {
    await page.setViewportSize(size)
    const merges: string[] = []
    await open(page, merges)
    const chip = await sourceCheckButton(page)
    await expect(chip).toHaveText('Check source 1')
    await chip.click()
    const item = page.getByTestId('suspect-item')
    await expect(item).toContainText('他不甘願的做起')
    await expect(item).toContainText('ends mid-phrase')
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    await item.getByRole('button', { name: /Merge with next/ }).click()
    await expect(page.locator('.review-suspect-item')).toHaveCount(0)
    expect(merges).toHaveLength(1)
    expect(JSON.parse(merges[0]).line_ids).toEqual([2, 3])
  })
}

// The button sits in the sticky toolbar's menu, so it can be pressed far down the list; the list it opens sits above the lines.
for (const view of ['simple', 'full'] as const) test(`${view} view: pressed far down the lines, the chip opens the list where the person is looking`, async ({ page }) => {
  await page.addInitScript((v) => localStorage.setItem('baihe.pref.title.view', JSON.stringify(v)), view)
  await page.setViewportSize({ width: 1280, height: 800 })
  await guardWrites(page)
  const lines = Array.from({ length: 40 }, (_, i) => row(i + 1, `第${i + 1}句`, i === 34))
  await page.route('**/api/review/dramas/3/lines?*', (route) =>
    route.fulfill({ json: { lines, page: 1, page_size: 40, total: 40, flagged_count: 1, untranslated_count: 40 } }))
  await page.route('**/api/source-suspect/dramas/3', (route) => route.fulfill({ json: {
    count: 1, items: [{ line_id: 35, idx: 34, zh: '第35句', note: 'ends mid-phrase', next_line_id: 36, next_zh: '第36句' }],
  } }))
  // Simple opens on the lines that need a look; focus=all shows every line, as the All switch does.
  await page.goto('/#/drama/3/review?focus=all')
  await expect(page.locator('.review-line:not(.review-skeleton)')).toHaveCount(40)
  await page.locator('[data-line-id="35"]').scrollIntoViewIfNeeded()
  await (await sourceCheckButton(page)).click()
  await expect(page.getByTestId('suspect-item')).toBeInViewport()
})

test('no Check source when no line is flagged', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 })
  await open(page, [])
  await page.unroute('**/api/source-suspect/dramas/3')
  await page.route('**/api/source-suspect/dramas/3', (route) => route.fulfill({ json: { count: 0, items: [] } }))
  await page.reload()
  await expect(page.locator('.review-line:not(.review-skeleton)')).not.toHaveCount(0)
  await expect(page.locator('.review-suspect-item')).toHaveCount(0)
})

// The mis-heard group sits in the same list; Use here posts one line with the text the person saw,
// Use everywhere posts the spelling alone. Checked in every theme and at phone width.
for (const theme of ['light', 'dark', 'sepia', 'oled']) {
  for (const [name, size] of [['desktop', { width: 1280, height: 900 }], ['phone', { width: 375, height: 800 }]] as const) {
    test(`${name}, ${theme}: May be mis-heard offers Use here, Use everywhere and Keep as heard`, async ({ page }) => {
      await page.addInitScript((t) => localStorage.setItem('baihe.theme', t), theme)
      await page.setViewportSize(size)
      const applies: string[] = []
      await open(page, [])
      await page.unroute('**/api/source-suspect/dramas/3')
      await page.route('**/api/source-suspect/dramas/3', (route) => route.fulfill({ json: { count: 0, items: [] } }))
      await page.route('**/api/misheard/dramas/3', (route) => route.fulfill({ json: {
        available: true, reason: '', lines_scanned: 3, truncated: false, suggestions: [{
          heard: '達羅赫', suggested: '達洛赫', source: 'glossary', heard_count: 2, suggested_count: 12, line_count: 2, term_id: 9,
          lines: [{ idx: 0, line_id: 1, zh: '達羅赫來了', start: 2, end: 4 }, { idx: 1, line_id: 2, zh: '達羅赫說話', start: 4, end: 6 }],
        }],
      } }))
      const remembers: string[] = []
      await page.route('**/api/misheard/dramas/3/remember', (route) => {
        remembers.push(route.request().postData() ?? '')
        return route.fulfill({ json: { lines_changed: 2, aliases_added: 1, applied: 2, skipped: 0 } })
      })
      await page.route('**/api/misheard/dramas/3/apply', (route) => {
        applies.push(route.request().postData() ?? '')
        return route.fulfill({ json: { applied: 1, skipped: 0 } })
      })
      const keeps: string[] = []
      await page.route('**/api/misheard/dramas/3/keep', (route) => {
        keeps.push(route.request().postData() ?? '')
        return route.fulfill({ json: { kept: 1 } })
      })
      await page.reload()
      await expect(page.locator('.review-line:not(.review-skeleton)')).not.toHaveCount(0)
      const chip = await sourceCheckButton(page)
      await expect(chip).toHaveText('Check source 1')
      await chip.click()
      const group = page.getByRole('group', { name: 'May be mis-heard' })
      await expect(group).toContainText('Maybe 達洛赫?')
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
      await group.getByRole('button', { name: 'Use here' }).first().click()
      await expect.poll(() => applies.length).toBe(1)
      await group.getByRole('button', { name: /^Use everywhere \(/ }).click()
      await expect.poll(() => applies.length).toBe(2)
      await group.getByRole('button', { name: 'Keep as heard' }).click()
      await expect.poll(() => keeps.length).toBe(1)
      expect(JSON.parse(keeps[0])).toEqual({ heard: '達羅赫', suggested: '達洛赫' })
      await group.getByRole('button', { name: 'Use everywhere and remember this spelling' }).click()
      await expect.poll(() => remembers.length).toBe(1)
      expect(JSON.parse(remembers[0])).toEqual({ heard: '達羅赫', suggested: '達洛赫', term_id: 9 })
      expect(applies.map((a) => JSON.parse(a))).toEqual([
        { heard: '達羅赫', suggested: '達洛赫', line_id: 1, expected_zh: '達羅赫來了' },
        { heard: '達羅赫', suggested: '達洛赫' },
      ])
    })
  }
}
