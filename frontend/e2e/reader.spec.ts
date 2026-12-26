import { execFileSync } from 'node:child_process'
import path from 'node:path'

import { expect, test, type Page } from '@playwright/test'
import { ME } from './authMocks'
import { hitHeight, installHitArea } from './hitArea'
import { e2eLibraryDir } from './e2eLibrary'

test.beforeEach(async ({ page }) => {
  await installHitArea(page)
})

// Reader page (#/read/<id>). The seeded API has dramas but no lines, so
// before every test this writes 90 lines for drama 2 straight into the
// throwaway library the test server uses and clears its reading progress.
// Paging, progress and preferences use the real API; the AI routes, engine
// list and exports are mocked.

const repoRoot = path.resolve(process.cwd(), '..')
const libraryDir = e2eLibraryDir(repoRoot)

function python(code: string) {
  execFileSync(process.env.PYTHON ?? 'python', ['-c', `import db\ndb.configure_library_dir(${JSON.stringify(libraryDir)})\n${code}`], { cwd: repoRoot })
}

test.beforeEach(() => {
  python(`
import contextlib
from core import Line
db.save_lines(2, [Line(idx=i, start=i * 2.0, end=i * 2.0 + 1.5, zh='第%d句话' % i, en='Line %d' % i) for i in range(90)])
with contextlib.closing(db.get_conn()) as c:
    c.execute('DELETE FROM progress WHERE drama_id = 2')
    c.commit()
`)
})

const frameRows = (page: Page) => page.frameLocator('iframe.reader-frame').locator('.line-row')
const label = (page: Page) => page.getByTestId('reader-page-label').first()

// Turning Edit on reloads the page frame. That frame is sandboxed, so Chromium
// gives it its own process, and a click sent before the new document has
// painted goes to the app page instead of the pencil. Two animation frames
// inside the frame mean it has drawn, as it has before a person can tap it.
async function turnOnEdit(page: Page) {
  await page.getByTestId('reader-edit-toggle').click()
  const frame = page.frameLocator('iframe.reader-frame')
  await expect(frame.locator('.edit-btn')).toHaveCount(40)
  await frame.locator('body').evaluate(() => new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done()))))
  return frame
}

const engines = (items: { name: string; free: boolean }[]) => (route: import('@playwright/test').Route) =>
  route.fulfill({
    json: { items: items.map((e) => ({ ...e, label: e.name, models: null, key_configured: true })) },
  })

test('opens at page 1, pages forward and updates ?page', async ({ page }) => {
  await page.goto('/#/read/2')
  await expect(page).toHaveURL(/#\/read\/2\?page=1$/)
  await expect(label(page)).toHaveText('Page 1 of 3')
  await expect(page.getByTestId('reader-metrics')).toContainText('90 lines')
  const frame = page.locator('iframe.reader-frame')
  await expect(frame).toHaveAttribute('sandbox', 'allow-scripts')
  await expect(frameRows(page)).toHaveCount(40)

  await page.getByRole('button', { name: 'Next page' }).click()
  await expect(page).toHaveURL(/#\/read\/2\?page=2$/)
  await expect(label(page)).toHaveText('Page 2 of 3')

  await page.getByLabel('Go to page').fill('3')
  await page.getByRole('button', { name: 'Go', exact: true }).click()
  await expect(page).toHaveURL(/page=3$/)
  await expect(frameRows(page)).toHaveCount(10)
  await expect(page.getByRole('button', { name: 'Next page' })).toBeDisabled()

  // Only sections with data: no media, vocabulary or glossary on this drama.
  await expect(page.locator('summary', { hasText: 'Words' })).toBeVisible()
  await expect(page.locator('summary', { hasText: 'Story tools' })).toBeVisible()
  // No note yet: a one-line link instead of an empty My notes fold; it opens the fold with the box focused.
  await expect(page.locator('summary', { hasText: 'My notes' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Add a note for this title' }).click()
  await expect(page.locator('summary', { hasText: 'My notes' })).toBeVisible()
  await expect(page.getByRole('textbox', { name: 'Notes' })).toBeFocused()
  await expect(page.getByRole('button', { name: 'Add a note for this title' })).toHaveCount(0)
  for (const t of ['Watch / listen', 'Vocabulary', 'Glossary']) {
    await expect(page.locator('summary', { hasText: t })).toHaveCount(0)
  }
})

test('Both, English and Original show one or both sides of each line without reloading the page', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/#/read/2')
  const row = frameRows(page).first()
  await expect(row).toBeVisible()
  await expect(row.locator('.raw-text')).toBeVisible()
  await expect(row.locator('.en-text')).toBeVisible()
  await page.getByRole('radio', { name: 'English' }).check({ force: true })
  await expect(row.locator('.raw-text')).toBeHidden()
  await expect(row.locator('.en-text')).toBeVisible()
  await page.getByRole('radio', { name: 'Original' }).check({ force: true })
  await expect(row.locator('.en-text')).toBeHidden()
  await expect(row.locator('.raw-text')).toBeVisible()
  // Kept in this browser: it comes back after a reload.
  await page.reload()
  await expect(page.getByRole('radio', { name: 'Original' })).toBeChecked()
  // Hidden is also true before the lines load, and a click that early can be overwritten by the load.
  await expect(frameRows(page).first().locator('.raw-text')).toBeVisible()
  await expect(frameRows(page).first().locator('.en-text')).toBeHidden()
  await page.getByRole('radio', { name: 'Both' }).check({ force: true })
  await expect(frameRows(page).first().locator('.en-text')).toBeVisible()
})

test('the chapter list searches, shows translated state and jumps to the chapter page', async ({ page }) => {
  const chapter = (number: number, title: string, first_idx: number, line_count: number, translated: number) =>
    ({ number, title, title_en: number === 2 ? 'The Fox' : '', part: 'Volume 1', first_idx, line_count, translated, reviewed: number === 1 ? 50 : 0 })
  await page.route('**/api/novel/dramas/2/line-chapters', (route) => route.fulfill({
    json: { drama_id: 2, source: 'lines', total_lines: 90, chapters: [chapter(1, 'Start', 0, 50, 50), chapter(2, 'Fox', 50, 40, 10)] },
  }))
  await page.goto('/#/read/2?page=1')
  await page.getByRole('button', { name: '1. Start' }).click()
  const sheet = page.getByRole('dialog', { name: 'Chapters' })
  await expect(sheet.getByText('10 of 40 translated')).toBeVisible()
  await expect(sheet.getByText('Translated, reviewed')).toBeVisible()
  await expect(sheet.getByText('Volume 1', { exact: true })).toHaveCount(1)
  await expect(sheet.getByText('The Fox')).toBeVisible()
  await sheet.getByLabel('Search chapters').fill('fox')
  await expect(sheet.getByText('Translated', { exact: true })).toHaveCount(0)
  await sheet.getByRole('button', { name: /2\. Fox/ }).click()
  await expect(page).toHaveURL(/page=2$/)
})

test('the page opened at its own URL runs its scripts in an opaque origin, not the app’s', async ({ page }) => {
  await page.goto('/api/reader/dramas/2/page.html?page=1')
  await expect(page.locator('.line-row')).toHaveCount(40)
  expect(await page.evaluate(() => typeof (window as unknown as { showDef?: unknown }).showDef)).toBe('function')
  expect(await page.evaluate(() => self.origin)).toBe('null')
  expect(await page.evaluate(() => { try { return document.cookie } catch { return 'blocked' } })).toBe('blocked')
})

test('a page that fails to load stays on the last good page and offers Retry', async ({ page }) => {
  await page.goto('/#/read/2?page=1')
  await expect(frameRows(page)).toHaveCount(40)
  let fail = true
  await page.route(/\/api\/reader\/dramas\/2\/page\?.*page=2/, (route) =>
    fail ? route.fulfill({ status: 500, json: { error: { code: 'internal', message: 'Something went wrong.' } } }) : route.fallback())
  await page.getByRole('button', { name: 'Next page' }).click()
  await expect(page.getByRole('alert')).toBeVisible()
  // The indicator and URL stay on page 1, whose text is still what is shown.
  await expect(label(page)).toHaveText('Page 1 of 3')
  await expect(page).toHaveURL(/page=1$/)
  await expect(page.locator('iframe.reader-frame')).toHaveCount(1)

  fail = false
  await page.getByRole('button', { name: 'Retry' }).click()
  await expect(page).toHaveURL(/page=2$/)
  await expect(label(page)).toHaveText('Page 2 of 3')
  await expect(frameRows(page)).toHaveCount(40)
  await expect(page.getByRole('alert')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Retry' })).toHaveCount(0)
})

test('changing lines per page keeps the first line in view', async ({ page }) => {
  await page.goto('/#/read/2?page=3')
  await expect(label(page)).toHaveText('Page 3 of 3')
  await page.getByRole('button', { name: 'Reading settings' }).click()
  const perPage = page.getByRole('spinbutton', { name: 'Lines per page' })
  await perPage.fill('20')
  await perPage.press('Enter')
  // Line 80 opened page 3 at 40 a page; at 20 a page it is on page 5.
  await expect(page).toHaveURL(/#\/read\/2\?page=5$/)
  await expect(label(page)).toHaveText('Page 5 of 5')
  await expect(frameRows(page)).toHaveCount(10)
})

test('text size and lines per page persist across a reload', async ({ page }) => {
  await page.goto('/#/read/2?page=1')
  await expect(frameRows(page)).toHaveCount(40)
  await page.getByRole('button', { name: 'Reading settings' }).click()
  await page.getByRole('button', { name: 'Larger text' }).click()
  await expect(page.getByLabel('Text size')).toHaveValue('23')
  const perPage = page.getByRole('spinbutton', { name: 'Lines per page' })
  await perPage.fill('20')
  await perPage.press('Enter')
  await expect(label(page)).toHaveText('Page 1 of 5')
  await expect(frameRows(page)).toHaveCount(20)

  await page.reload()
  await expect(label(page)).toHaveText('Page 1 of 5')
  await page.getByRole('button', { name: 'Reading settings' }).click()
  await expect(page.getByLabel('Text size')).toHaveValue('23')
  const stored = await page.evaluate(() => JSON.parse(localStorage.getItem('baihe.reader.prefs') ?? '{}'))
  expect(stored).toMatchObject({ fontSize: 23, chapterSize: 20 })
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog', { name: 'Reading settings' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Reading settings' })).toBeFocused()
})

test('a page shown just before the sign-in overlay does not save its progress under it', async ({ page }) => {
  await page.goto('/#/read/2')
  await expect(label(page)).toHaveText('Page 1 of 3')
  const posts: unknown[] = []
  page.on('request', (r) => {
    if (r.url().endsWith('/api/reader/dramas/2/progress') && r.method() === 'POST') posts.push(r.postDataJSON())
  })
  await page.route('**/api/auth/me', (r) => r.fulfill({ json: ME.signedOut }))
  // The overlay comes up as soon as page 2 shows, well inside the second its save waits.
  await page.evaluate(() => {
    const shown = document.querySelector('[data-testid="reader-page-label"]')!
    new MutationObserver(() => {
      if (shown.textContent?.includes('Page 2')) document.dispatchEvent(new Event('visibilitychange', { bubbles: true }))
    }).observe(shown, { childList: true, subtree: true, characterData: true })
  })
  await page.getByRole('button', { name: 'Next page' }).click()
  await expect(page.getByRole('dialog', { name: "You've been signed out" })).toBeVisible()
  await page.waitForTimeout(1800)
  expect(posts.filter((p) => (p as { page: number }).page === 2)).toEqual([])
})

test('resumes at the saved page and saves progress', async ({ page }) => {
  python('db.save_progress(2, last_line_idx=45, last_page=2, percent_complete=51.1)')
  const saved = page.waitForRequest((r) => r.url().endsWith('/api/reader/dramas/2/progress') && r.method() === 'POST')
  await page.goto('/#/read/2')
  await expect(page.getByText('Resumed at page 2.')).toBeVisible()
  await expect(page).toHaveURL(/page=2$/)
  await expect(label(page)).toHaveText('Page 2 of 3')
  expect((await saved).postDataJSON()).toEqual({ page: 2, chapter_size: 40, at_ms: expect.any(Number), sent_at_ms: expect.any(Number) })

  await page.getByRole('button', { name: 'Dismiss' }).click()
  await expect(page.getByText('Resumed at page 2.')).toHaveCount(0)
  await page.getByRole('button', { name: 'Next page' }).click()
  await expect(page).toHaveURL(/page=3$/)
})

test('an old tab whose address names a page saves nothing until a page is turned', async ({ page }) => {
  python('db.save_progress(2, last_line_idx=89, last_page=3, percent_complete=100)')
  const posts: number[] = []
  page.on('request', (r) => {
    if (r.url().endsWith('/api/reader/dramas/2/progress') && r.method() === 'POST') posts.push((r.postDataJSON() as { page: number }).page)
  })
  await page.goto('/#/read/2?page=1')
  await expect(label(page)).toHaveText('Page 1 of 3')
  await expect(frameRows(page)).toHaveCount(40)
  // Proving a non-event: a page that is shown would be saved after a second.
  await page.waitForTimeout(1800)
  expect(posts).toEqual([])
  await page.getByRole('button', { name: 'Next page' }).click()
  await expect(label(page)).toHaveText('Page 2 of 3')
  await expect.poll(() => posts, { timeout: 5000 }).toEqual([2])
})

test('a phone that sleeps just after a page shows does not put back the place read elsewhere since', async ({ page }) => {
  await page.clock.install()
  await page.goto('/#/read/2')
  await expect(label(page)).toHaveText('Page 1 of 3')
  await page.clock.runFor(1500)
  // Held from here, so the save for page 2 is still waiting when the phone goes to sleep.
  await page.clock.pauseAt(new Date(Date.now() + 60_000))
  await page.getByRole('button', { name: 'Next page' }).click()
  await expect(label(page)).toHaveText('Page 2 of 3')
  const shown = await page.evaluate(() => Date.now())
  python('db.save_progress(2, last_line_idx=89, last_page=3, percent_complete=100)')
  const saved = page.waitForResponse((r) => r.url().endsWith('/api/reader/dramas/2/progress') && r.request().method() === 'POST')
  // As a closed lid: eight hours pass and the waiting save runs on waking.
  await page.clock.fastForward('08:00:00')
  expect((await saved).request().postDataJSON()).toMatchObject({ page: 2, at_ms: shown })
  const overview = await page.request.get('/api/reader/dramas/2/overview')
  expect(await overview.json()).toMatchObject({ last_page: 3 })
})

test('an empty title says so and links to Source', async ({ page }) => {
  await page.goto('/#/read/1')
  await expect(page.getByText('No lines to read yet.')).toBeVisible()
  await expect(page.getByRole('link', { name: 'Add lines on Transcribe' })).toHaveAttribute('href', '#/drama/1/source')
  await expect(page.locator('iframe')).toHaveCount(0)
})

test('the library detail panel links to the reader', async ({ page }) => {
  await page.goto('/#/library')
  // Scoped to the Library's drama list and the details sheet, so the
  // Continue shelf and Library tools can't match.
  await page.getByRole('region', { name: 'Titles' }).getByRole('button', { name: "Details: Heaven Official's Blessing" }).click()
  await page.getByRole('dialog', { name: "Heaven Official's Blessing" }).getByRole('link', { name: 'Read', exact: true }).click()
  await expect(page).toHaveURL(/#\/read\/2/)
  await expect(label(page)).toHaveText('Page 1 of 3')
})

test('a title with a video to play has the Watch / listen fold, closed until it is opened', async ({ page }) => {
  await page.route('**/api/reader/dramas/2/media', (r) => r.fulfill({ json: { original: 'video', narration: false, caption_tracks: [] } }))
  const player = page.locator('details.section').filter({ has: page.locator('summary', { hasText: 'Watch / listen' }) })
  await page.goto('/#/read/2')
  await expect(label(page)).toHaveText('Page 1 of 3')
  await expect(player).toHaveCount(1)
  await expect(player).not.toHaveAttribute('open')
  await player.locator('summary').click()
  await expect(player).toHaveAttribute('open', '')
  await expect(player.locator('video')).toBeVisible()
})

test('a History row resumes reading', async ({ page }) => {
  python('db.save_progress(2, last_line_idx=45, last_page=2, percent_complete=51.1)')
  await page.goto('/#/history')
  const link = page.getByRole('main').getByRole('link', { name: "Read Heaven Official's Blessing", exact: true }).first()
  await expect(link).toHaveAttribute('href', '#/read/2')
  await link.click()
  await expect(page).toHaveURL(/#\/read\/2\?page=2$/)
  await expect(page.getByText('Resumed at page 2.')).toBeVisible()
})

test('Clear wiki uses the two-step confirm', async ({ page }) => {
  await page.route('**/api/translate/engines', engines([{ name: 'ollama', free: true }]))
  await page.route((url) => url.pathname.endsWith('/api/reader/dramas/2/wiki'), (route) =>
    route.fulfill({
      json: {
        drama_id: 2,
        entry_types: ['character'],
        entries: [{ id: 1, entry_type: 'character', name: 'Xie Lian', aliases: null, description: 'A god.', attributes: {}, first_seen_line_idx: 0, known_through_line_idx: 10 }],
      },
    }),
  )
  const cleared: unknown[] = []
  await page.route('**/api/reader/dramas/2/wiki/clear', (route) => {
    cleared.push(route.request().postDataJSON())
    return route.fulfill({ json: { drama_id: 2, cleared: true } })
  })
  await page.goto('/#/read/2?page=1')
  await expect(frameRows(page)).toHaveCount(40)
  await page.locator('summary', { hasText: 'Universe wiki' }).click()
  await page.getByRole('button', { name: 'Clear wiki' }).click()
  expect(cleared).toEqual([])
  await page.keyboard.press('Escape')
  await expect(page.getByRole('button', { name: 'Confirm clear wiki' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Clear wiki' }).click()
  await page.getByRole('button', { name: 'Confirm clear wiki' }).click()
  await expect.poll(() => cleared).toEqual([{ confirm: true }])
})

test('a busy AI shows the 429 copy and Try again repeats the request', async ({ page }) => {
  await page.route('**/api/translate/engines', engines([{ name: 'ollama', free: true }]))
  const bodies: unknown[] = []
  await page.route('**/api/reader/dramas/2/story/who', (route) => {
    bodies.push(route.request().postDataJSON())
    return bodies.length === 1
      ? route.fulfill({ status: 429, json: { error: { code: 'rate_limited', message: 'busy' } } })
      : route.fulfill({ json: { drama_id: 2, answer: 'A wandering god.' } })
  })
  await page.goto('/#/read/2?page=2')
  await expect(frameRows(page)).toHaveCount(40)
  await page.locator('summary', { hasText: 'Story tools' }).click()
  await page.getByLabel('Who is…').fill('Xie Lian')
  await page.getByRole('button', { name: 'Ask', exact: true }).first().click()
  await expect(page.getByText('The AI is busy with another request. Try again in a moment.')).toBeVisible()
  await page.getByRole('button', { name: 'Try again' }).click()
  await expect(page.getByText('A wandering god.')).toBeVisible()
  // Spoiler-free (default on): scoped to the last line of page 2.
  expect(bodies[1]).toEqual({ name: 'Xie Lian', engine: 'ollama', up_to_line_idx: 79 })
})

test('a 429 part-way through a wiki update resumes where it stopped', async ({ page }) => {
  await page.route('**/api/translate/engines', engines([{ name: 'ollama', free: true }]))
  const froms: number[] = []
  await page.route('**/api/reader/dramas/2/wiki/update', (route) => {
    froms.push(route.request().postDataJSON().from_line_idx)
    if (froms.length === 1) return route.fulfill({ json: { drama_id: 2, updated: 3, remaining: 50, next_line_idx: 40 } })
    if (froms.length === 2) return route.fulfill({ status: 429, json: { error: { code: 'rate_limited', message: 'busy' } } })
    return route.fulfill({ json: { drama_id: 2, updated: 2, remaining: 0, next_line_idx: null } })
  })
  await page.goto('/#/read/2?page=1')
  await expect(frameRows(page)).toHaveCount(40)
  await page.locator('summary', { hasText: 'Universe wiki' }).click()
  await page.getByRole('button', { name: 'Update wiki' }).click()
  await expect(page.getByText('The AI is busy with another request. Try again in a moment.')).toBeVisible()
  await page.getByRole('button', { name: 'Try again' }).click()
  await expect(page.getByText('Done. Updated 2 entries.')).toBeVisible()
  expect(froms).toEqual([0, 40, 40])

  await page.locator('summary', { hasText: 'Ask about the story' }).click()
  await expect(page.getByText('Q&A can use lines after this page. In a title over 300 lines it reads only the first 300.')).toBeVisible()

  const ask = page.locator('details', { has: page.locator('summary', { hasText: 'Ask about the story' }) })
  await page.route('**/api/reader/dramas/2/ask', (route) =>
    route.fulfill({ json: { drama_id: 2, answer: 'She is the elder sister.', first_lines_only: 300 } }))
  await ask.getByLabel('Question').fill('Who is she?')
  await ask.getByRole('button', { name: 'Ask', exact: true }).click()
  await expect(ask.getByText('Read only the first 300 lines, so later parts are missing.')).toBeVisible()

  // "Uses <engine> · Change" opens Story tools and focuses its picker.
  await expect(ask.getByText('Uses Ollama')).toBeVisible()
  await ask.getByRole('button', { name: 'Change' }).click()
  await expect(page.getByRole('combobox', { name: 'AI engine' })).toBeFocused()
})

test('a paid engine refused with 403 shows the paid copy', async ({ page }) => {
  await page.route('**/api/translate/engines', engines([{ name: 'claude', free: false }]))
  await page.route('**/api/reader/dramas/2/story/explain', (route) =>
    route.fulfill({ status: 403, json: { error: { code: 'forbidden', message: 'Not allowed.' } } }),
  )
  await page.goto('/#/read/2?page=1')
  await expect(frameRows(page)).toHaveCount(40)
  await page.locator('summary', { hasText: 'Story tools' }).click()
  await page.getByLabel('Explain').fill('Heaven official')
  await page.getByRole('button', { name: 'Explain', exact: true }).click()
  await expect(page.getByText("This lookup uses a paid engine, which this account can't use.")).toBeVisible()
})

test('sentence cards without media permission say audio was left out', async ({ page }) => {
  await page.route('**/api/reader/dramas/2/vocab', (route) =>
    route.fulfill({
      json: {
        drama_id: 2,
        count: 2,
        words: [
          { word: '你好', reading: 'nǐ hǎo', definitions: ['hello'], language: 'zh', first_seen_line_idx: 0, export_rich: true },
          { word: '朋友', reading: 'péng you', definitions: ['friend'], language: 'zh', first_seen_line_idx: 1, export_rich: false },
        ],
      },
    }),
  )
  await page.route((url) => url.pathname.endsWith('/api/reader/dramas/2/vocab/export.apkg') && url.searchParams.get('rich') === 'true', (route) =>
    route.fulfill({
      body: 'deck',
      headers: {
        'Content-Type': 'application/octet-stream',
        'Content-Disposition': 'attachment; filename="drama_2_vocab_sentence.apkg"',
        'X-Audio-Omitted': 'true',
        'X-Clips-Missing': 'true',
      },
    }),
  )
  await page.goto('/#/read/2?page=1')
  await expect(frameRows(page)).toHaveCount(40)
  await page.locator('summary', { hasText: 'Vocabulary' }).click()
  await expect(page.getByRole('button', { name: 'Queue 0 for sentence cards' })).toBeDisabled()
  await page.getByLabel(/朋友/).check()
  await expect(page.getByRole('button', { name: 'Queue 1 for sentence cards' })).toBeEnabled()
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Sentence cards (.apkg)' }).click()
  expect((await download).suggestedFilename()).toBe('drama_2_vocab_sentence.apkg')
  await expect(page.getByText('Audio left out (needs media playback permission).')).toBeVisible()
  await expect(page.getByText('Some cards have no audio clip: it could not be cut from the recording.')).toBeVisible()
})

// ---- "Edit in Translate" links (the Reader's glossary and characters are read-only) ----

const TERM = { id: 1, term_original: '谢怜', term_translation: 'Xie Lian', notes: '', category: null, policy: null, enforce_exact: false, aliases: [], banned_translations: [] }

async function mockEditLinks(page: Page, permissions: string[]) {
  await page.route('**/api/translate/engines', engines([{ name: 'ollama', free: true }]))
  await page.route('**/api/glossary/dramas/2/terms', (route) => route.fulfill({ json: [TERM] }))
  await page.route('**/api/reader/dramas/2/story/relationships', (route) =>
    route.fulfill({ json: { drama_id: 2, characters: [{ name: 'Xie Lian' }], relationships: [], truncated: false } }))
  await page.route('**/api/auth/me', (route) =>
    route.fulfill({
      json: {
        auth_enabled: true, signed_in: true, sign_in_configured: true, zone: 'pc', permissions,
        user: { id: 1, email: 'o@example.com', display_name: 'Owner', is_admin: false, is_local_owner: false },
      },
    }))
}

async function openMap(page: Page) {
  await page.locator('summary', { hasText: 'Story tools' }).click()
  await page.getByRole('button', { name: 'Map relationships' }).click()
  await expect(page.getByRole('heading', { name: 'Characters', level: 2 })).toBeVisible()
}

test('Edit in Translate opens the title’s Glossary, then Characters, in the Translate stage', async ({ page }) => {
  await mockEditLinks(page, ['library.read', 'lines.read', 'lines.edit'])
  await page.goto('/#/read/2?page=1')
  await page.locator('summary', { hasText: 'Glossary' }).click()
  await page.getByRole('link', { name: 'Edit in Translate' }).click()
  await expect(page).toHaveURL(/#\/drama\/2\/translate\?focus=glossary$/)
  await expect(page.locator('#translate-glossary')).toBeInViewport()

  await page.goto('/#/read/2?page=1')
  await openMap(page)
  // The Glossary section stays open from the first visit, so pick this link by its target.
  await page.locator('a[href$="focus=characters"]').click()
  await expect(page).toHaveURL(/#\/drama\/2\/translate\?focus=characters$/)
  // Characters starts folded; the link opens it.
  await expect(page.locator('#translate-characters')).toBeInViewport()
})

test('a member gets no AI engine picker: Story tools send no engine', async ({ page }) => {
  await page.route('**/api/translate/engines', engines([{ name: 'claude', free: false }, { name: 'ollama', free: true }]))
  await page.route('**/api/auth/me', (r) => r.fulfill({ json: {
    auth_enabled: true, signed_in: true, sign_in_configured: true, zone: 'internet',
    user: { id: 5, email: 'kim@example.com', display_name: 'Kim', is_admin: false, is_local_owner: false },
    permissions: ['library.read', 'lines.read', 'jobs.start'],
  } }))
  const bodies: unknown[] = []
  await page.route('**/api/reader/dramas/2/story/who', (route) => {
    bodies.push(route.request().postDataJSON())
    return route.fulfill({ json: { drama_id: 2, answer: 'A wandering god.' } })
  })
  await page.goto('/#/read/2?page=2')
  await expect(frameRows(page)).toHaveCount(40)
  await page.locator('summary', { hasText: 'Story tools' }).click()
  await expect(page.getByTestId('reader-engine-chosen')).toHaveText('The AI engine is chosen for you.')
  await expect(page.getByRole('combobox', { name: 'AI engine' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Show options' })).toHaveCount(0)
  await page.getByLabel('Who is…').fill('Xie Lian')
  await page.getByRole('button', { name: 'Ask', exact: true }).first().click()
  await expect(page.getByText('A wandering god.')).toBeVisible()
  expect(bodies[0]).toEqual({ name: 'Xie Lian', up_to_line_idx: 79 })
})

test('no Edit in Translate link without the lines.edit permission', async ({ page }) => {
  await mockEditLinks(page, ['library.read', 'lines.read'])
  await page.goto('/#/read/2?page=1')
  await page.locator('summary', { hasText: 'Glossary' }).click()
  await expect(page.getByText('Xie Lian')).toBeVisible()
  await openMap(page)
  await expect(page.getByRole('link', { name: 'Edit in Translate' })).toHaveCount(0)
})

// ---- phone layout (390x844, touch) ----

test.describe('phone', () => {
  test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true })

  test('a title that fails to load says This title, not Loading', async ({ page }) => {
    await page.route('**/api/library/dramas/2', (route) =>
      route.fulfill({ status: 500, json: { error: { code: 'internal', message: 'Something went wrong.' } } }))
    await page.goto('/#/read/2?page=1')
    await expect(page.getByRole('alert')).toBeVisible()
    await expect(page.locator('.reader-title')).toHaveText('This title')
  })

  test('library cards have a 44px Read link, hidden in select mode', async ({ page }) => {
    await page.goto('/')
    await expect(page.getByTestId('drama-count')).toBeVisible()
    // Scoped to the Library's drama list (the Continue shelf has its own links).
    const list = page.getByRole('region', { name: 'Titles' })
    await expect(list.locator('.drama-card-read')).toHaveCount(3)
    const read = list.getByRole('link', { name: "Read Heaven Official's Blessing", exact: true })
    expect(await hitHeight(read)).toBeGreaterThanOrEqual(44)
    await list.getByRole('button', { name: 'Select', exact: true }).tap()
    await expect(list.locator('.drama-card-read')).toHaveCount(0)
    await page.getByRole('region', { name: 'Selection' }).getByRole('button', { name: 'Done', exact: true }).tap()
    await list.getByRole('link', { name: "Read Heaven Official's Blessing", exact: true }).tap()
    await expect(page).toHaveURL(/#\/read\/2\?page=1$/)
  })

  test('fits the width, keeps 44px targets and puts Go to in the Aa sheet', async ({ page }) => {
    await page.goto('/#/read/2?page=1')
    await expect(frameRows(page)).toHaveCount(40)
    const { scroll, client } = await page.evaluate(() => ({
      scroll: document.documentElement.scrollWidth,
      client: document.documentElement.clientWidth,
    }))
    expect(scroll).toBeLessThanOrEqual(client)

    const bar = page.locator('.reader-bottom')
    await expect(bar).toBeVisible()
    for (const name of ['Previous page', 'Next page']) {
      const box = await bar.getByRole('button', { name }).boundingBox()
      expect(box!.height).toBeGreaterThanOrEqual(44)
      expect(box!.width).toBeGreaterThanOrEqual(44)
    }
    const head = await page.locator('.reader-phone-head').boundingBox()
    expect(head!.height).toBeGreaterThanOrEqual(48)

    await page.getByRole('button', { name: 'Reading settings' }).tap()
    const sheet = page.getByRole('dialog', { name: 'Reading settings' })
    await expect(sheet).toBeVisible()
    await expect(sheet.getByLabel('Width')).toHaveCount(0)
    // The Field (i) help button is the shared pattern with a padded hit area.
    const small = await sheet.locator('select, input:not([type=checkbox]), button:not(.field-help-btn, .toggle), label:has(> input[type=checkbox])').evaluateAll((els) =>
      els
        .filter((e) => (e as HTMLElement).offsetParent !== null)
        .map((e) => ({ h: window.hitHeight(e), t: (e.textContent ?? '').trim() || e.getAttribute('aria-label') }))
        .filter(({ h }) => h < 44),
    )
    expect(small).toEqual([])
    // A Toggle's 24px box reaches 44px through its ::after, so probe what answers above and below its centre.
    const reach = await sheet.getByRole('switch', { name: 'Spoiler-free' }).evaluate((el) => {
      const r = el.getBoundingClientRect()
      const x = r.left + r.width / 2
      const cy = r.top + r.height / 2
      const mine = (y: number) => el.contains(document.elementFromPoint(x, y))
      return mine(cy - 21.5) && mine(cy + 21.5)
    })
    expect(reach, 'Spoiler-free toggle hit area is under 44px').toBe(true)
    await expect(sheet.getByTestId('reader-metrics')).toContainText('90 lines')
    await sheet.getByLabel('Go to page').fill('2')
    await sheet.getByRole('button', { name: 'Go', exact: true }).tap()
    await expect(page).toHaveURL(/page=2$/)
    await sheet.getByRole('button', { name: 'Close' }).tap()
    await bar.getByRole('button', { name: 'Next page' }).tap()
    await expect(page).toHaveURL(/page=3$/)
    await expect(label(page)).toHaveText('Page 3 of 3')
  })

  test('a failed page keeps a 44px Retry and stays on the last good page', async ({ page }) => {
    await page.goto('/#/read/2?page=1')
    await expect(frameRows(page)).toHaveCount(40)
    await page.route(/\/api\/reader\/dramas\/2\/page\?.*page=2/, (route) =>
      route.fulfill({ status: 500, json: { error: { code: 'internal', message: 'Something went wrong.' } } }))
    await page.locator('.reader-bottom').getByRole('button', { name: 'Next page' }).tap()
    await expect(page.getByRole('alert')).toBeVisible()
    await expect(page.locator('iframe.reader-frame')).toHaveCount(1)
    const retry = await page.getByRole('button', { name: 'Retry' }).boundingBox()
    expect(retry!.height).toBeGreaterThanOrEqual(44)
  })

  test('Edit in Translate is reachable on a phone and lands on the Glossary', async ({ page }) => {
    await mockEditLinks(page, ['library.read', 'lines.read', 'lines.edit'])
    await page.goto('/#/read/2?page=1')
    // On a phone the sections under the text live in the Tools sheet.
    await page.getByRole('button', { name: 'Tools', exact: true }).tap()
    await page.locator('summary', { hasText: 'Glossary' }).click()
    await page.getByRole('link', { name: 'Edit in Translate' }).tap()
    await expect(page).toHaveURL(/#\/drama\/2\/translate\?focus=glossary$/)
    await expect(page.locator('#translate-glossary')).toBeInViewport()
  })
})

// ---- Install readiness: the word splitter and genanki ----

const readiness = (page: Page, over: Record<string, boolean>) =>
  page.route('**/api/setup/readiness', (route) => route.fulfill({ json: { jieba: true, sudachi: true, kiwi: true, genanki: true, ...over } }))

test('Look up words is off with an Install fix when the word splitter is missing', async ({ page }) => {
  await readiness(page, { jieba: false })
  await page.goto('/#/read/2?page=1')
  await expect(frameRows(page)).toHaveCount(40)
  await expect(page.getByRole('button', { name: 'Look up words on this page' })).toBeDisabled()
  const need = page.getByTestId('needs-word_splitter')
  await expect(need).toContainText('needs jieba')
  await expect(need.getByRole('link', { name: 'Open Diagnostics' })).toHaveAttribute('href', /package=jieba/)
})

test('Anki decks are off, and the word list stays, when genanki is missing', async ({ page }) => {
  await readiness(page, { genanki: false })
  await page.route('**/api/reader/dramas/2/vocab', (route) =>
    route.fulfill({
      json: {
        drama_id: 2, count: 1,
        words: [{ word: '朋友', reading: 'péng you', definitions: ['friend'], language: 'zh', first_seen_line_idx: 1, export_rich: true }],
      },
    }),
  )
  await page.goto('/#/read/2?page=1')
  await expect(frameRows(page)).toHaveCount(40)
  await page.locator('summary', { hasText: 'Vocabulary' }).click()
  await expect(page.getByRole('button', { name: 'Sentence cards (.apkg)' })).toBeDisabled()
  await expect(page.getByRole('link', { name: 'Anki deck (.apkg)' })).toHaveCount(0)
  await expect(page.getByRole('link', { name: 'Word list (.csv)' })).toBeVisible()
  await expect(page.getByTestId('needs-anki')).toContainText('genanki')
})

test('the pencil edits one line and the page shows the new text', async ({ page }) => {
  await page.goto('/#/read/2?page=1')
  await expect(frameRows(page)).toHaveCount(40)
  await expect(page.frameLocator('iframe.reader-frame').locator('.edit-btn')).toHaveCount(0)

  const frame = await turnOnEdit(page)
  await frame.locator('#ln2 .edit-btn').click()

  const box = page.getByTestId('reader-edit-box')
  await expect(box).toHaveValue('Line 2')
  await box.fill('Line two, fixed')
  await page.getByRole('button', { name: 'Save' }).click()
  await expect(page.locator('.reader-edit-form')).toHaveCount(0)
  await expect(frame.locator('#ln2 .en-text')).toHaveText('Line two, fixed')
})

test('saving unchanged text sends nothing, and Escape closes the box', async ({ page }) => {
  let posts = 0
  await page.route(/\/lines\/\d+$/, (route) => {
    posts += 1
    return route.fallback()
  })
  await page.goto('/#/read/2?page=1')
  await expect(frameRows(page)).toHaveCount(40)
  const frame = await turnOnEdit(page)
  await frame.locator('#ln1 .edit-btn').click()
  await page.getByRole('button', { name: 'Save' }).click()
  await expect(page.getByTestId('reader-edit-box')).toHaveCount(0)
  expect(posts).toBe(0)

  await frame.locator('#ln1 .edit-btn').click()
  await page.getByTestId('reader-edit-box').press('Escape')
  await expect(page.getByTestId('reader-edit-box')).toHaveCount(0)
})

test('an open draft is kept when another pencil is clicked', async ({ page }) => {
  await page.goto('/#/read/2?page=1')
  await expect(frameRows(page)).toHaveCount(40)
  const frame = await turnOnEdit(page)
  await frame.locator('#ln1 .edit-btn').click()
  await page.getByTestId('reader-edit-box').fill('My draft')
  await frame.locator('#ln3 .edit-btn').click()
  await expect(page.getByTestId('reader-edit-box')).toHaveValue('My draft')
})

test('Replace everywhere changes the selected words, not a longer one that starts the same', async ({ page }) => {
  await page.goto('/#/read/2')
  const frame = await turnOnEdit(page)
  await frame.locator('#ln1 .en-text').selectText()
  await frame.locator('body').dispatchEvent('mouseup')
  const panel = page.getByRole('form', { name: 'Replace everywhere' })
  await panel.getByLabel('With').fill('First words')
  await panel.getByRole('button', { name: 'Preview' }).click()
  // "Line 10" to "Line 19" hold the text "Line 1" too.
  await panel.getByRole('button', { name: 'Replace in 1 lines' }).click()
  await expect(panel).toContainText('Replaced in 1 lines.')
  await expect(frame.locator('#ln1 .en-text')).toHaveText('First words')
  await expect(frame.locator('#ln10 .en-text')).toHaveText('Line 10')
})

test('a save over text that changed meanwhile is refused and the typed text is kept', async ({ page }) => {
  let body: { en?: string; expected?: { en?: string } } | null = null
  await page.route(/\/lines\/\d+$/, (route) => {
    body = route.request().postDataJSON()
    return route.fulfill({
      status: 409,
      json: { code: 'conflict', message: "This title's lines changed since you loaded them -- reload and try again." },
    })
  })
  await page.goto('/#/read/2?page=1')
  await expect(frameRows(page)).toHaveCount(40)
  const frame = await turnOnEdit(page)
  await frame.locator('#ln2 .edit-btn').click()
  await page.getByTestId('reader-edit-box').fill('Mine')
  await page.getByRole('button', { name: 'Save' }).click()
  await expect(page.getByRole('alert').filter({ hasText: 'this line changed since you opened it' })).toBeVisible()
  await expect(page.getByTestId('reader-edit-box')).toHaveValue('Mine')
  expect(body).toEqual({ en: 'Mine', expected: { en: 'Line 2' } })
})

// The seeded novel, marked as one that is read aloud.
const narratedTitle = (page: Page) =>
  page.route('**/api/library/dramas/2', async (route) => {
    const response = await route.fetch()
    return route.fulfill({ response, json: { ...(await response.json()), content_mode: 'novel_narration' } })
  })

test('Listen starts the narration job on a narrated title and the player appears when it finishes', async ({ page }) => {
  const config = (track: boolean) => ({
    drama_id: 2, narration_language: 'en', narration_language_options: ['en'],
    tts_engines: [{ key: 'omnivoice', label: 'OmniVoice' }], default_engine: 'omnivoice',
    blocker: null, gpu_required: true, speakable_line_count: 90, track_available: track,
  })
  let started = false
  let finished = false
  await narratedTitle(page)
  await page.route('**/api/listen/dramas/2/config', (route) => route.fulfill({ json: config(finished) }))
  await page.route('**/api/listen/dramas/2/run', async (route) => {
    expect(route.request().postDataJSON()).toEqual({ tts_engine: 'omnivoice', narration_language: 'en' })
    started = true
    await route.fulfill({ json: { job_id: 'narration_2' } })
  })
  // No such job until the run is posted, as on a fresh page load.
  await page.route('**/api/jobs/*', (route) =>
    route.fulfill({ status: 404, json: { error: { code: 'not_found', message: 'No such job.' } } }))
  await page.route('**/api/jobs/narration_2', (route) => {
    if (!started) return route.fallback()
    finished = true
    return route.fulfill({
      json: {
        job_id: 'narration_2', status: 'done', outcome: 'ok', progress: 1, message: 'Done', error: null,
        description: null, gpu_touching: false, started_at: 1, finished_at: 2, updated_at: 2,
      },
    })
  })
  await page.route('**/api/reader/dramas/2/media', (route) =>
    route.fulfill({ json: { drama_id: 2, original: null, narration: finished, caption_tracks: [] } }))
  await page.goto('/#/read/2?page=1')
  await expect(frameRows(page)).toHaveCount(40)
  await page.getByRole('button', { name: 'Listen' }).click()
  await expect(page.locator('audio')).toHaveCount(1)
  await expect(page.getByRole('button', { name: 'Listen' })).toHaveCount(0)
})

for (const [name, config, reason] of [
  ['the voice package is missing', { blocker: null, tts_engines: [{ key: 'omnivoice', label: 'OmniVoice', unavailable_reason: 'OmniVoice is not installed. Install it in Diagnostics.' }] },
    'OmniVoice is not installed. Install it in Diagnostics.'],
  ['no voice engine is installed', { blocker: 'No voice engine is installed. Install one in Diagnostics.', tts_engines: [{ key: 'omnivoice', label: 'OmniVoice', unavailable_reason: 'OmniVoice is not installed. Install it in Diagnostics.' }] },
    'No voice engine is installed. Install one in Diagnostics.'],
  ['a character is stored with a removed engine', { blocker: 'Wei Ying: The F5-TTS engine was removed. Pick another voice engine.', tts_engines: [{ key: 'omnivoice', label: 'OmniVoice', unavailable_reason: null }] },
    'The F5-TTS engine was removed.'],
] as const) {
  test(`Listen is disabled with the reason when ${name}`, async ({ page }) => {
    await narratedTitle(page)
    await page.route('**/api/listen/dramas/2/config', (route) => route.fulfill({
      json: {
        drama_id: 2, narration_language: 'en', narration_language_options: ['en'], default_engine: 'omnivoice',
        gpu_required: false, speakable_line_count: 90, track_available: false, ...config,
      },
    }))
    await page.route('**/api/reader/dramas/2/media', (route) =>
      route.fulfill({ json: { drama_id: 2, original: null, narration: false, caption_tracks: [] } }))
    await page.goto('/#/read/2?page=1')
    await expect(frameRows(page)).toHaveCount(40)
    await expect(page.getByRole('button', { name: 'Listen' })).toBeDisabled()
    await expect(page.getByRole('status').filter({ hasText: reason })).toBeVisible()
  })
}

test('Add as term opens the term the glossary already has instead of replacing it', async ({ page }) => {
  const saved = { id: 5, term_original: '姑姑', term_translation: 'Aunt', notes: 'Gugu', category: 'honorific', policy: null, enforce_exact: false, aliases: ['姑'], banned_translations: [] }
  const posts: { id?: number }[] = []
  await page.route('**/api/glossary/dramas/2/terms', (route) => {
    if (route.request().method() === 'GET') return route.fulfill({ json: [saved] })
    const body = route.request().postDataJSON() as { id?: number }
    posts.push(body)
    return body.id
      ? route.fulfill({ json: { ...saved, ...body } })
      : route.fulfill({ status: 409, json: { error: { code: 'conflict', message: 'The glossary already has that term.', details: { reason: 'term_exists', term_id: saved.id } } } })
  })
  await page.goto('/#/read/2?page=1')
  const frame = await turnOnEdit(page)
  await frame.locator('body').evaluate(() => window.parent.postMessage({ baiheReader: 'select', text: 'Auntie' }, '*'))
  await page.getByRole('button', { name: 'Add as term' }).click()
  const editor = page.getByRole('form', { name: 'Edit term' })
  await editor.getByRole('textbox', { name: 'Original' }).fill('姑姑')
  await editor.getByRole('button', { name: 'Save changes' }).click()
  await expect(editor.getByRole('alert')).toContainText('“姑姑” is already in the glossary as “Aunt”.')

  await editor.getByRole('button', { name: 'Edit the existing term' }).click()
  await expect(editor.getByRole('textbox', { name: 'Translated name' })).toHaveValue('Auntie')
  await expect(editor.getByRole('textbox', { name: 'Notes' })).toHaveValue('Gugu')
  await editor.getByRole('button', { name: 'Save changes' }).click()
  await expect(editor).toHaveCount(0)
  expect(posts[1]).toEqual({ id: 5, term_original: '姑姑', term_translation: 'Auntie', category: 'honorific', notes: 'Gugu' })
})
