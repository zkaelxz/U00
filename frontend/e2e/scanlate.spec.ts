import { expect, test } from '@playwright/test'

import { ME } from './authMocks'
import { SHOTS_DIR } from './comicMocks'
import { mockScanlate } from './scanlateMocks'

// The Comic page's Translate panel at the desktop viewport. All /api calls
// are mocked (comicMocks + scanlateMocks); nothing may fall through.

test('the Translate panel opens beside the pages and closes without moving them', async ({ page }) => {
  await mockScanlate(page, { pageCount: 3, lastPage: 1 })
  await page.goto('/#/comic/7?page=1')
  await expect(page.getByTestId('comic-page-label')).toHaveText('Page 1 of 3')
  const stage = page.getByTestId('comic-stage')
  const before = (await stage.boundingBox())!
  await page.getByRole('button', { name: 'Translate', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Translate pages' })
  await expect(panel).toBeVisible()
  const beside = (await panel.boundingBox())!
  const shifted = (await stage.boundingBox())!
  expect(beside.x).toBeGreaterThanOrEqual(shifted.x + shifted.width - 1)
  expect(shifted.y).toBeCloseTo(before.y, 0)
  await page.getByRole('button', { name: 'Close Translate' }).click()
  await expect(panel).toHaveCount(0)
  expect((await stage.boundingBox())!.y).toBeCloseTo(before.y, 0)
})

test('translate all pages, follow the job, then read the typeset pages', async ({ page }) => {
  const s = await mockScanlate(page, { pageCount: 3, lastPage: 1 })
  await page.goto('/#/comic/7?page=1')
  await expect(page.getByTestId('comic-page-label')).toHaveText('Page 1 of 3')
  const typeset = page.getByRole('button', { name: 'Typeset' })
  await expect(typeset).toBeDisabled()

  await page.getByRole('button', { name: 'Translate', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Translate pages' })
  await expect(panel).toBeVisible()
  // Only engines with a key are offered; the unusable default falls back.
  const engine = panel.getByLabel('AI engine', { exact: true })
  await expect(engine).toHaveValue('ollama')
  await expect(engine.locator('option')).toHaveCount(1)
  // The closed select shows the engine's name; its description is in the field help.
  await expect(engine.locator('option')).toHaveText('Ollama')
  await expect(panel.locator('.field-help-text', { hasText: 'Keys stay on the PC' })).toContainText('Ollama: Ollama (free, local)')

  await panel.getByRole('button', { name: 'Translate the rest' }).click()
  await expect(panel.getByTestId('job-status')).toHaveText(/Done · Pages: 3 translated\./)
  expect(s.runs).toEqual([{ mode: 'missing', engine: 'ollama', detect_backend: 'auto', art_captions: false }])
  // The viewer reloaded: typeset images are available now.
  await expect(typeset).toBeEnabled()
  await expect.poll(() => s.images.some((i) => i.endsWith(':rendered'))).toBe(true)
  // Notes are text, never markup.
  await panel.getByText('This page', { exact: true }).click()
  await expect(panel.getByLabel('Page 1 notes').getByText('<b>1 region</b> had no translation.')).toBeVisible()
  if (SHOTS_DIR) await page.screenshot({ path: `${SHOTS_DIR}/scanlate-desktop.png`, fullPage: true })
  expect(s.unmocked).toEqual([])
})

test('closing the panel while a job runs still loads the typeset pages when it finishes', async ({ page }) => {
  const s = await mockScanlate(page, { pageCount: 3, lastPage: 1 })
  await page.goto('/#/comic/7?page=1')
  await expect(page.getByTestId('comic-page-label')).toHaveText('Page 1 of 3')
  const typeset = page.getByRole('button', { name: 'Typeset' })
  await expect(typeset).toBeDisabled()

  const tools = page.getByRole('button', { name: 'Translate', exact: true })
  await tools.click()
  const panel = page.getByRole('region', { name: 'Translate pages' })
  await panel.getByRole('button', { name: 'Translate the rest' }).click()
  await expect.poll(() => s.runs.length).toBe(1)
  await tools.click()
  await expect(panel).toHaveCount(0)

  await expect(typeset).toBeEnabled({ timeout: 15000 })
  expect(s.unmocked).toEqual([])
})

test('redo pages needs a second press, export gives a download', async ({ page }) => {
  const s = await mockScanlate(page, { pageCount: 3, lastPage: 1 })
  await page.goto('/#/comic/7?page=2')
  // Wait for the pages before clicking: while they load, the pager appears in
  // the sticky bar and shifts the Translate button. Playwright then retries the
  // click with scrollIntoView({ block: 'end' }), which on a sticky element
  // scrolls the page back to page 1.
  await expect(page.getByTestId('comic-page-label')).toHaveText('Page 2 of 3')
  await page.getByRole('button', { name: 'Translate', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Translate pages' })
  await panel.getByText('This page', { exact: true }).click()
  // A page's hand-edited text boxes are replaced, so the first press only asks.
  await panel.getByRole('button', { name: 'Start fresh' }).click()
  expect(s.runs).toEqual([])
  await panel.getByRole('button', { name: 'Start fresh' }).press('Escape')
  await expect(panel.getByRole('button', { name: 'Redo page 2' })).toHaveCount(0)
  expect(s.runs).toEqual([])
  await panel.getByLabel('How', { exact: true }).selectOption('full')
  await panel.getByRole('button', { name: 'Start fresh' }).click()
  await panel.getByRole('button', { name: 'Redo page 2' }).click()
  await expect(panel.getByTestId('job-status')).toHaveText(/Done/)
  expect(s.runs.at(-1)).toMatchObject({ mode: 'page', page_id: 7 * 100 + 2 })
  expect(s.runs.at(-1)).not.toHaveProperty('keep_text')

  await panel.getByLabel('Pages', { exact: true }).selectOption('all')
  await panel.getByLabel('How', { exact: true }).selectOption('keep_text')
  await panel.getByRole('button', { name: 'Start fresh' }).click()
  expect(s.runs).toHaveLength(1)
  await panel.getByRole('button', { name: 'Redo all pages' }).click()
  await expect.poll(() => s.runs.length).toBe(2)
  expect(s.runs.at(-1)).toMatchObject({ mode: 'all', confirm: true, keep_text: true })
  await expect(panel.getByTestId('job-status')).toHaveText(/Done/)

  await panel.getByLabel('Pages', { exact: true }).selectOption('chosen')
  await panel.getByLabel('Which pages', { exact: true }).fill('1-2')
  await panel.getByRole('button', { name: 'Start fresh' }).click()
  await panel.getByRole('button', { name: 'Redo the chosen pages' }).click()
  await expect.poll(() => s.runs.length).toBe(3)
  expect(s.runs.at(-1)).toMatchObject({ mode: 'pages', page_ids: [701, 702], confirm: true })

  await panel.getByRole('button', { name: 'Export ZIP' }).click()
  await expect(panel.getByRole('link', { name: 'Download ZIP' })).toHaveAttribute(
    'href', '/api/artifacts/dramas/7/scanlate_zip')
  expect(s.exports).toEqual([{ formats: ['zip'] }])
  expect(s.unmocked).toEqual([])
})

test('an empty title shows the upload panel; picking files uploads them', async ({ page }) => {
  const s = await mockScanlate(page, { pageCount: 0, lastPage: 1 })
  await page.goto('/#/comic/7')
  const panel = page.getByRole('region', { name: 'Translate pages' })
  await expect(panel).toBeVisible()
  // Until a page exists the engine, run and export controls stay hidden; only the upload shows.
  await expect(panel.getByRole('button', { name: 'Translate the rest' })).toHaveCount(0)
  await panel.getByLabel('Page images or PDFs').setInputFiles([
    { name: 'a.png', mimeType: 'image/png', buffer: Buffer.from('x') },
    { name: 'b.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.4') },
  ])
  await panel.getByRole('button', { name: 'Upload pages' }).click()
  await expect(panel.getByText('Added 2 pages. 1 tall strip was sliced.')).toBeVisible()
  expect(s.uploads).toBe(1)
  // A type the server refuses is caught before sending.
  await panel.getByLabel('Page images or PDFs').setInputFiles([
    { name: 'c.gif', mimeType: 'image/gif', buffer: Buffer.from('x') },
  ])
  await expect(panel.getByRole('alert')).toHaveText(/use PNG, JPEG, WebP or PDF/)
  await expect(panel.getByRole('button', { name: 'Upload pages' })).toBeDisabled()
  expect(s.unmocked).toEqual([])
})

test('a missing OpenCV switches the run buttons off and says where to install it', async ({ page }) => {
  const s = await mockScanlate(page, { pageCount: 3, lastPage: 1 })
  await page.route('**/api/setup/readiness', (r) => r.fulfill({ json: { cv2: false, pytesseract: true, tesseract_program: true, paddle_ocr: true } }))
  await page.goto('/#/comic/7?page=1')
  await page.getByRole('button', { name: 'Translate', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Translate pages' })
  await expect(panel.getByTestId('needs-scanlate_opencv')).toContainText('opencv-python')
  await expect(panel.getByRole('button', { name: 'Translate the rest' })).toBeDisabled()
  await expect(panel.getByRole('link', { name: 'Open Diagnostics' })).toHaveAttribute('href', /opencv-python/)
  expect(s.runs).toEqual([])
})

test('opening the panel when the bar wraps to three rows leaves its heading below the sticky bar', async ({ page }) => {
  await mockScanlate(page, { pageCount: 3, lastPage: 1 })
  await page.setViewportSize({ width: 1000, height: 800 })
  await page.goto('/#/comic/7?page=1')
  await expect(page.getByTestId('comic-page-label')).toHaveText('Page 1 of 3')
  await page.getByRole('button', { name: 'Translate', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Translate pages' })
  await expect(panel).toBeVisible()
  const heading = panel.locator('.card-title, h2').first()
  await expect(heading).toBeVisible()
  // Scrolling to the panel settles over a few frames.
  await expect
    .poll(async () => {
      const bar = await page.locator('.comic-top').boundingBox()
      const head = await heading.boundingBox()
      return bar && head ? head.y - (bar.y + bar.height) : -999
    })
    .toBeGreaterThanOrEqual(0)
})

test('the warnings menu stays in the bar and jumps to a page with its box marked', async ({ page }) => {
  await mockScanlate(page, { pageCount: 4, lastPage: 1 })
  await page.route(/\/api\/scanlate\/dramas\/7\/run-notes$/, (route) =>
    route.fulfill({
      json: {
        drama_id: 7,
        pages: [
          { page_id: 702, ordinal: 2, notes: [{ level: 'warning', message: 'Region 2 had no translation and was left as the original.' }] },
          { page_id: 703, ordinal: 3, notes: [{ level: 'warning', message: 'No bubbles found on this page. That is normal for covers and splash art.' }] },
        ],
      },
    }),
  )
  await page.goto('/#/comic/7?page=1')
  const menu = page.locator('.comic-warning-menu')
  await expect(menu.getByText('Warnings (2)')).toBeVisible()
  await menu.getByText('Warnings (2)').click()
  await expect(menu.getByRole('button', { name: 'Next warning (page 2)' })).toBeVisible()
  await menu.getByText('Text boxes left in the original language (1)').click()
  await expect(menu.getByText('Text box numbered 2 on the page has no translation')).toBeVisible()
  await menu.getByRole('button', { name: 'Next warning (page 2)' }).click()
  await expect(page.getByTestId('comic-page-label')).toHaveText('Page 2 of 4')
})

test('English as I read: Automatic leaves a fresh title alone, On (chosen on the series page) reads ahead from the first page', async ({ page }) => {
  const s = await mockScanlate(page, { pageCount: 3, lastPage: 1 })
  await page.goto('/#/comic/7?page=1')
  await page.getByRole('button', { name: 'Translate', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Translate pages' })
  // The panel no longer holds the choice: it lives on the series page.
  await expect(panel.getByRole('switch', { name: 'English as I read' })).toHaveCount(0)
  await page.waitForTimeout(2600)
  expect(s.runs).toEqual([])
  await page.evaluate(() => localStorage.setItem('baihe.pref.comic.englishAsIRead.7', '"on"'))
  await page.reload()
  await expect.poll(() => s.runs.length, { timeout: 8000 }).toBe(1)
  expect(s.runs[0]).toMatchObject({ mode: 'missing', read_ahead_from: expect.any(Number) })
})

test('the panel shows how many pages are in English, and Add pages is a closed fold once the title has pages', async ({ page }) => {
  const s = await mockScanlate(page, { pageCount: 3, lastPage: 1 })
  await page.goto('/#/comic/7?page=1')
  await page.getByRole('button', { name: 'Translate', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Translate pages' })
  await expect(panel.getByText('3 of 3 pages in English')).toBeVisible()
  await expect(panel.getByRole('progressbar', { name: 'Pages in English' })).toHaveAttribute('value', '3')
  const add = panel.getByText('Add pages', { exact: true })
  await expect(add).toBeVisible()
  await expect(panel.getByRole('button', { name: 'Choose pages' })).toBeHidden()
  await add.click()
  await expect(panel.getByRole('button', { name: 'Choose pages' })).toBeVisible()
  await expect(panel.getByText('Engine and options', { exact: true })).toBeVisible()
  expect(s.unmocked).toEqual([])
})

for (const [whose, owner, sends] of [['another account', '2', false], ['the same account', String(ME.signedIn.user?.id), true]] as const) {
  test(`view and read-ahead choices kept by ${whose} wait for the account check`, async ({ page }) => {
    const s = await mockScanlate(page, { pageCount: 3, lastPage: 1 })
    let up = false
    await page.route('**/api/auth/me', (r) => (up ? r.fulfill({ json: { ...ME.signedIn, permissions: ['library.read', 'jobs.start'] } }) : r.fulfill({ status: 503, json: {} })))
    await page.addInitScript((id) => {
      if (localStorage.getItem('baihe.accountOwner')) return
      localStorage.setItem('baihe.accountOwner', id)
      localStorage.setItem('baihe.pref.comic.englishAsIRead.7', '"on"')
      localStorage.setItem('baihe.pref.comic.view.7', JSON.stringify({ mode: 'vertical', rtl: true }))
    }, owner)
    const pushed: string[] = []
    page.on('request', (r) => { if (r.method() === 'POST' && r.url().endsWith('/view-prefs')) pushed.push(r.url()) })
    await page.goto('/#/comic/7?page=1')
    await expect(page.getByTestId('comic-page-label')).toHaveText('Page 1 of 3')
    await page.waitForTimeout(2600)
    expect(s.runs).toEqual([])
    expect(pushed).toEqual([])
    up = true
    // A /me retry may answer first and start the page over without its address.
    await page.goto('/#/comic/7?page=1')
    await page.reload()
    await expect(page.getByTestId('comic-page-label')).toHaveText('Page 1 of 3')
    if (sends) {
      await expect.poll(() => s.runs.length, { timeout: 8000 }).toBe(1)
      expect(pushed).toHaveLength(1)
    } else {
      await page.waitForTimeout(2600)
      expect(s.runs).toEqual([])
      expect(pushed).toEqual([])
    }
  })
}

test('view choices are not sent once another tab has signed someone else in', async ({ page, context, baseURL }) => {
  const s = await mockScanlate(page, { pageCount: 3, lastPage: 1 })
  await context.addCookies([{ name: 'baihe_csrf', value: 'csrf-first', url: baseURL! }])
  let up = true
  await page.route('**/api/auth/me', (r) => (up ? r.fulfill({ json: ME.signedIn }) : r.fulfill({ status: 503, json: {} })))
  await page.addInitScript((id) => {
    localStorage.setItem('baihe.accountOwner', id)
    localStorage.setItem('baihe.pref.comic.view.7', JSON.stringify({ mode: 'vertical', rtl: true }))
  }, String(ME.signedIn.user?.id))
  const pushed: string[] = []
  page.on('request', (r) => { if (r.method() === 'POST' && r.url().endsWith('/view-prefs')) pushed.push(r.url()) })
  let answer = () => {}
  const held = new Promise<void>((resolve) => { answer = resolve })
  await page.route(/\/view-prefs$/, async (r) => {
    if (r.request().method() === 'GET') await held
    return r.fallback()
  })
  await page.goto('/#/comic/7?page=1')
  await expect(page.getByTestId('comic-page-label')).toHaveText('Page 1 of 3')
  up = false
  await context.addCookies([{ name: 'baihe_csrf', value: 'csrf-second', url: baseURL! }])
  const answered = page.waitForResponse((r) => r.url().endsWith('/view-prefs'))
  answer()
  await answered
  await page.waitForTimeout(500)
  expect(pushed).toEqual([])
  expect(s.unmocked).toEqual([])
})
