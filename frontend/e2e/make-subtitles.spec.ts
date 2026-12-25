import { expect, test } from '@playwright/test'

import { DRAMA_ID, NO_LINES, mockMakeSubtitles } from './makeSubtitlesMocks'
import { mockSources, posted } from './sourcesMocks'

// File to English SRT from the Add page's box. Every API call is mocked; nothing is
// created, transcribed or translated for real.

const AUDIO = { name: 'My Show.mp3', mimeType: 'audio/mpeg', buffer: Buffer.from('abc') }
const card = (page: import('@playwright/test').Page) => page.getByRole('region', { name: 'Add' })
const options = (c: import('@playwright/test').Locator) => c.getByText('Change options', { exact: true }).click()

test('four clicks: choose a file and language, make subtitles, download', async ({ page }) => {
  const m = await mockMakeSubtitles(page)
  await page.goto('/#/make-subtitles')
  const c = card(page)
  const primary = c.getByRole('button', { name: 'Make English subtitles' })
  // Nothing to run until a file or a link is given.
  await expect(primary).toHaveCount(0)
  expect(m.created).toHaveLength(0)

  await c.getByLabel('Audio or video file').setInputFiles(AUDIO)
  await expect(c.getByTestId('add-found')).toHaveText('Found: an audio file, “My Show.mp3”, 3 B.')
  await expect(c.getByTestId('add-plan')).toHaveText('Transcribe it as Chinese speech on this PC, then translate it with DeepSeek.')
  await options(c)
  await c.getByLabel('Source language').selectOption('ja')
  await expect(c.getByTestId('add-plan')).toHaveText('Transcribe it as Japanese speech on this PC, then translate it with DeepSeek.')
  await expect(primary).toBeEnabled()
  expect(m.created, 'nothing is called before the primary').toHaveLength(0)
  await primary.click()

  const download = page.waitForEvent('download')
  await c.getByRole('button', { name: 'Download SRT' }).click()
  const d = await download
  expect(d.suggestedFilename()).toBe('My Show.srt')
  expect(m.created).toEqual([{ source_language: 'ja', media_type: 'audio_drama', title_en: 'My Show' }])
  expect(m.uploads).toHaveLength(1)
  expect(m.translateRuns).toHaveLength(1)
  expect(m.translateRuns[0]).toMatchObject({ engine: 'deepseek' })
  await expect(c.getByRole('link', { name: 'Review lines' })).toHaveAttribute('href', `#/drama/${DRAMA_ID}/review`)
  await expect(c.getByRole('link', { name: 'Open title' })).toHaveAttribute('href', `#/drama/${DRAMA_ID}`)
})

test('shows the steps while it runs and a reload reattaches to the job', async ({ page }) => {
  const m = await mockMakeSubtitles(page, { holdFirst: true })
  await page.goto('/#/make-subtitles')
  const c = card(page)
  await c.getByLabel('Audio or video file').setInputFiles(AUDIO)
  await c.getByRole('button', { name: 'Make English subtitles' }).click()
  const status = c.getByRole('status')
  await expect(status.getByRole('listitem')).toHaveText([/Upload/, /Transcribe 40%/, /Translate/, /Export/])
  await expect(status.locator('[aria-current="step"]')).toHaveText(/Transcribe/)
  await expect(status).toBeFocused()

  await page.reload()
  await expect(card(page).getByRole('status').locator('[aria-current="step"]')).toHaveText(/Transcribe/)
  expect(m.created, 'the reload does not start another run').toHaveLength(1)

  m.release()
  // Release is followed by two 1.5 s job polls (transcribe, then translate) and the export fetch, so the default 5 s budget is
  // only just enough on an idle machine and not on a busy CI runner.
  await expect(card(page).getByRole('button', { name: 'Download SRT' })).toBeVisible({ timeout: 20_000 })
})

test('a transcription that ended while the page was closed carries on with the engine picked for the run', async ({ page }) => {
  const m = await mockMakeSubtitles(page, { holdFirst: true })
  // Registered after the mock's, so it wins: a second engine with a key, to pick.
  await page.route('**/api/translate/engines', (r) => r.fulfill({ json: {
    items: [
      { name: 'deepseek', label: 'DeepSeek.', free: false, models: null, key_configured: true },
      { name: 'openai', label: 'OpenAI.', free: false, models: null, key_configured: true },
    ],
    default_engine: 'deepseek',
  } }))
  await page.goto('/#/make-subtitles')
  const c = card(page)
  await c.getByLabel('Audio or video file').setInputFiles(AUDIO)
  await options(c)
  await c.getByLabel('Translator').selectOption('openai')
  await c.getByRole('button', { name: 'Make English subtitles' }).click()
  await expect(c.getByRole('status').locator('[aria-current="step"]')).toHaveText(/Transcribe/)
  // Another translator picked meanwhile (the Library's box shares the remembered pick) is for the next file.
  await page.evaluate(() => localStorage.setItem('baihe.pref.makeSubtitles.engine', JSON.stringify('deepseek')))

  await page.goto('about:blank')
  m.release()
  await page.goto('/#/make-subtitles')
  await expect(card(page).getByRole('button', { name: 'Download SRT' })).toBeVisible({ timeout: 20_000 })
  await expect(card(page).getByText(/Lost track/)).toHaveCount(0)
  expect(m.created, 'coming back does not start another run').toHaveLength(1)
  expect(m.translateRuns).toHaveLength(1)
  expect(m.translateRuns[0]).toMatchObject({ engine: 'openai' })
})

test('the box remembers the translator picked for the next file', async ({ page }) => {
  await mockMakeSubtitles(page)
  await page.route('**/api/translate/engines', (r) => r.fulfill({ json: {
    items: [
      { name: 'deepseek', label: 'DeepSeek.', free: false, models: null, key_configured: true },
      { name: 'openai', label: 'OpenAI.', free: false, models: null, key_configured: true },
    ],
    default_engine: 'deepseek',
  } }))
  await page.goto('/#/make-subtitles')
  const c = card(page)
  await c.getByLabel('Audio or video file').setInputFiles(AUDIO)
  await options(c)
  await c.getByLabel('Translator').selectOption('openai')

  await page.reload()
  await card(page).getByLabel('Audio or video file').setInputFiles(AUDIO)
  await options(card(page))
  await expect(card(page).getByLabel('Translator')).toHaveValue('openai')
})

test('a run saved at the export step fetches the subtitles on return', async ({ page }) => {
  const m = await mockMakeSubtitles(page)
  await page.addInitScript((id) => {
    if (!localStorage.getItem('baihe.pref.makeSubtitles.run')) localStorage.setItem('baihe.pref.makeSubtitles.run', JSON.stringify({ dramaId: id, step: 'export' }))
  }, DRAMA_ID)
  await page.goto('/#/make-subtitles')
  await expect(card(page).getByRole('button', { name: 'Download SRT' })).toBeVisible()
  expect(m.translateRuns).toHaveLength(0)
})

test('a failure names its step and links to that stage', async ({ page }) => {
  await mockMakeSubtitles(page, { failJob: 'translate' })
  await page.goto('/#/make-subtitles')
  const c = card(page)
  await c.getByLabel('Audio or video file').setInputFiles(AUDIO)
  await c.getByRole('button', { name: 'Make English subtitles' }).click()
  await expect(c.getByRole('alert')).toBeVisible()
  await expect(c.getByText('Failed at Translate.')).toBeVisible()
  // The job's own reason, without the exception's class name.
  await expect(c.getByRole('alert')).toHaveText('The translator refused the request.')
  await expect(c.getByRole('link', { name: 'Fix in Translate' })).toHaveAttribute('href', `#/drama/${DRAMA_ID}/translate`)
  // The failure is the first thing in the card, above the form it asks the viewer to fix.
  const failedY = (await c.getByText('Failed at Translate.').boundingBox())!.y
  expect(failedY).toBeLessThan((await c.getByLabel('Audio or video file').boundingBox())!.y)
  expect(failedY).toBeLessThan((await c.getByRole('button', { name: 'Make English subtitles' }).boundingBox())!.y)
})

test('a file of the wrong type or an empty file is refused before a title is created', async ({ page }) => {
  const m = await mockMakeSubtitles(page)
  await page.goto('/#/make-subtitles')
  const c = card(page)
  await c.getByLabel('Audio or video file').setInputFiles({ name: 'notes.txt', mimeType: 'text/plain', buffer: Buffer.from('abc') })
  await c.getByRole('button', { name: 'Make English subtitles' }).click()
  await expect(c.getByRole('alert')).toHaveText(/^That file type is not supported\./)
  await c.getByLabel('Audio or video file').setInputFiles({ name: 'Empty.mp3', mimeType: 'audio/mpeg', buffer: Buffer.alloc(0) })
  await c.getByRole('button', { name: 'Make English subtitles' }).click()
  await expect(c.getByRole('alert')).toHaveText('That file is empty.')
  expect(m.created).toHaveLength(0)
  expect(m.uploads).toHaveLength(0)
})

test('a transcription that found no lines stops there with its reason instead of translating', async ({ page }) => {
  const m = await mockMakeSubtitles(page, { noLines: true })
  await page.goto('/#/make-subtitles')
  const c = card(page)
  await c.getByLabel('Audio or video file').setInputFiles(AUDIO)
  await c.getByRole('button', { name: 'Make English subtitles' }).click()
  await expect(c.getByRole('alert')).toHaveText(NO_LINES)
  await expect(c.getByText('Failed at Transcribe.')).toBeVisible()
  await expect(c.getByRole('link', { name: 'Fix in Transcribe' })).toHaveAttribute('href', `#/drama/${DRAMA_ID}/source`)
  expect(m.translateRuns).toHaveLength(0)
})

test('a video file creates a video drama and the title can be changed', async ({ page }) => {
  const m = await mockMakeSubtitles(page)
  await page.goto('/#/make-subtitles')
  const c = card(page)
  await c.getByLabel('Audio or video file').setInputFiles({ name: 'ep1.mp4', mimeType: 'video/mp4', buffer: Buffer.from('abc') })
  await options(c)
  await c.getByLabel('Title').fill('Episode One')
  await c.getByLabel('English variant').selectOption('en-GB')
  await c.getByRole('button', { name: 'Make English subtitles' }).click()
  await expect(c.getByRole('button', { name: 'Download SRT' })).toBeVisible()
  expect(m.created).toEqual([{ source_language: 'zh', media_type: 'video_drama', title_en: 'Episode One' }])
  expect(m.translateRuns[0]).toMatchObject({ locale: 'en-GB' })
})

test('Make another clears the typed title but keeps the file-independent choices', async ({ page }) => {
  const m = await mockMakeSubtitles(page)
  await page.goto('/#/make-subtitles')
  const c = card(page)
  await c.getByLabel('Audio or video file').setInputFiles(AUDIO)
  await options(c)
  await c.getByLabel('Title').fill('Typed Title')
  await c.getByLabel('English variant').selectOption('en-GB')
  await c.getByRole('button', { name: 'Make English subtitles' }).click()
  await c.getByRole('button', { name: 'Make another' }).click()

  // Back to the empty box; the next file shows the same choices again.
  await expect(c.getByRole('button', { name: 'Make English subtitles' })).toHaveCount(0)
  await c.getByLabel('Audio or video file').setInputFiles({ name: 'Second.mp3', mimeType: 'audio/mpeg', buffer: Buffer.from('abc') })
  await options(c)
  await expect(c.getByLabel('Title')).toHaveValue('')
  await expect(c.getByLabel('English variant')).toHaveValue('en-GB')
  await c.getByRole('button', { name: 'Make English subtitles' }).click()
  await expect(c.getByRole('button', { name: 'Download SRT' })).toBeVisible()
  expect(m.created.map((x) => (x as { title_en: string }).title_en)).toEqual(['Typed Title', 'Second'])
})

test('Cancel during the upload aborts it and says the title was kept', async ({ page }) => {
  const m = await mockMakeSubtitles(page, { holdUpload: true })
  await page.goto('/#/make-subtitles')
  const c = card(page)
  await c.getByLabel('Audio or video file').setInputFiles(AUDIO)
  await c.getByRole('button', { name: 'Make English subtitles' }).click()
  await expect(c.getByRole('status').locator('[aria-current="step"]')).toHaveText(/Upload/)
  await c.getByRole('button', { name: 'Cancel' }).click()

  await expect(c.getByText('Cancelled. The title was kept.')).toBeVisible()
  await expect(c.getByRole('link', { name: 'Open title' })).toHaveAttribute('href', `#/drama/${DRAMA_ID}`)
  await expect(c.getByRole('alert')).toHaveCount(0)
  expect(m.translateRuns).toHaveLength(0)
})

test('a job cancelled elsewhere shows the same note instead of resetting silently', async ({ page }) => {
  await mockMakeSubtitles(page, { cancelledJob: true })
  await page.goto('/#/make-subtitles')
  const c = card(page)
  await c.getByLabel('Audio or video file').setInputFiles(AUDIO)
  await c.getByRole('button', { name: 'Make English subtitles' }).click()
  await expect(c.getByText('Cancelled. The title was kept.')).toBeVisible()
  await expect(c.getByRole('link', { name: 'Open title' })).toHaveAttribute('href', `#/drama/${DRAMA_ID}`)
})

test('a run saved at the upload step shows a note with a link to the title on reload', async ({ page }) => {
  await mockMakeSubtitles(page)
  await page.addInitScript((id) => {
    if (!localStorage.getItem('baihe.pref.makeSubtitles.run')) localStorage.setItem('baihe.pref.makeSubtitles.run', JSON.stringify({ dramaId: id, step: 'upload' }))
  }, DRAMA_ID)
  await page.goto('/#/make-subtitles')
  const c = card(page)
  await expect(c.getByText('The last run stopped before the upload finished.')).toBeVisible()
  await expect(c.getByRole('link', { name: 'Open title' })).toHaveAttribute('href', `#/drama/${DRAMA_ID}`)
})

test('Choose a file opens the file chooser', async ({ page }) => {
  await mockMakeSubtitles(page)
  await page.goto('/#/make-subtitles')
  const chooser = page.waitForEvent('filechooser')
  await card(page).getByRole('button', { name: 'Choose a file' }).click()
  await chooser
})

test('the translator list says it is loading, then fills in', async ({ page }) => {
  await mockMakeSubtitles(page)
  let release = () => {}
  const gate = new Promise<void>((r) => { release = r })
  await page.route('**/api/translate/engines', async (route) => {
    await gate
    await route.fulfill({ json: { items: [{ name: 'deepseek', label: 'DeepSeek.', free: false, models: null, key_configured: true }], default_engine: 'deepseek' } })
  })
  await page.goto('/#/make-subtitles')
  await card(page).getByLabel('Audio or video file').setInputFiles(AUDIO)
  await options(card(page))
  const select = card(page).getByLabel('Translator')
  await expect(select).toBeDisabled()
  await expect(select.locator('option')).toHaveText(['Loading translators...'])
  release()
  await expect(select).toBeEnabled()
  await expect(select.locator('option')).toHaveText(['DeepSeek'])
})

test('a failed translator list shows a banner with Retry', async ({ page }) => {
  await mockMakeSubtitles(page)
  let calls = 0
  await page.route('**/api/translate/engines', (route) => {
    calls += 1
    return calls === 1
      ? route.fulfill({ status: 500, json: { error: { code: 'internal_error', message: 'boom' } } })
      : route.fulfill({ json: { items: [{ name: 'deepseek', label: 'DeepSeek.', free: false, models: null, key_configured: true }], default_engine: 'deepseek' } })
  })
  await page.goto('/#/make-subtitles')
  const c = card(page)
  await c.getByLabel('Audio or video file').setInputFiles(AUDIO)
  await options(c)
  await expect(c.getByRole('alert').getByRole('button', { name: 'Retry' })).toBeVisible()
  await c.getByRole('button', { name: 'Retry' }).click()
  await expect(c.getByLabel('Translator')).toBeEnabled()
  await expect(c.getByRole('alert')).toHaveCount(0)
})

test('the English variant options are spelled out', async ({ page }) => {
  await mockMakeSubtitles(page)
  await page.goto('/#/make-subtitles')
  const c = card(page)
  await c.getByLabel('Audio or video file').setInputFiles(AUDIO)
  await options(c)
  await expect(c.getByLabel('English variant').locator('option')).toHaveText([/^(Default \(.+\)|Settings default)$/, 'English (US)', 'English (UK)', 'English (Australia)'])
})

test('Add hands a name to Browse, whose result opens and is added to the Library in one tap', async ({ page }) => {
  const s = await mockSources(page)
  const created: Record<string, unknown>[] = []
  await page.route((u) => u.pathname === '/api/dramas', (r) => {
    if (r.request().method() !== 'POST') return r.fallback()
    created.push(r.request().postDataJSON() as Record<string, unknown>)
    return r.fulfill({ status: 201, json: { id: 77 } })
  })
  const followed: Record<string, unknown>[] = []
  await page.route('**/api/sources/tracked', (r) => {
    if (r.request().method() !== 'POST') return r.fallback()
    followed.push(r.request().postDataJSON() as Record<string, unknown>)
    return r.fulfill({ json: [] })
  })
  await page.route('**/api/sources/tracked/auto-import', (r) => {
    followed.push(r.request().postDataJSON() as Record<string, unknown>)
    return r.fulfill({ json: [] })
  })
  await page.goto('/#/make-subtitles')
  await expect(page.getByRole('heading', { name: 'Add', exact: true, level: 1 })).toBeVisible()
  const box = page.getByRole('textbox', { name: 'Paste a link, or type a name to search' })
  await box.fill('Heaven')
  await box.press('Enter')
  await expect(page.getByRole('heading', { name: 'Browse', level: 1 })).toBeVisible()
  await expect.poll(() => posted(s, '/api/sources/search').length).toBe(1)
  expect(posted(s, '/api/sources/search')[0].body).toEqual({ query: 'Heaven' })
  await page.getByRole('button', { name: 'Cancel' }).click()
  const results = page.getByTestId('search-results')
  // The result rows only open a series; adding lives on the open series, once.
  await expect(results.getByRole('button', { name: 'Add to Library' })).toHaveCount(0)
  await results.getByRole('button', { name: /^Open on / }).first().click()
  const panel = page.getByRole('region', { name: 'Series' })
  await panel.getByRole('button', { name: '♡ Add to Library' }).click()
  await expect(panel.getByRole('link', { name: 'In your Library: Open' })).toHaveAttribute('href', '#/drama/77')
  // The same press follows the series for new chapters, with downloads on.
  await expect(panel.getByText('Tracked', { exact: true })).toBeVisible()
  expect(followed).toEqual([
    { source: 'alpha', series_id: 'a0', tracked: true, drama_id: 77 },
    { source: 'alpha', series_id: 'a0', auto_import: true },
  ])
  expect(created).toHaveLength(1)
  expect(created[0]).toMatchObject({ translate_title: true })
  expect(String(created[0].source_url)).toMatch(/^https?:\/\//)
})
