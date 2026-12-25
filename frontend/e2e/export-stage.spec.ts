import { expect, test } from './fixtures'
import type { Page } from '@playwright/test'

import { asMediaType, exportBlock, mockExportReady, openExportBlock } from './exportBlocks'
import { FIRST_OPEN, SEEDED_OPEN, expectOpen, mockSoftsubRun, summaryOf } from './exportBlocksCases'
import { withExportAss, withExportLines } from './stageLineMocks'

// Reads, the ASS/subtitle text and the flag actions hit the real seeded API
// (the seeded dramas have no lines, so counts are zero and flags write
// nothing). Job starts are mocked: no ffmpeg runs.

const job = (status: string, extra: object = {}) => ({
  job_id: 'fake-export', status, progress: 0.5, message: 'encoding', error: null, description: null,
  gpu_touching: false, started_at: 1, finished_at: null, updated_at: 1, ...extra,
})

// The seeded drama has no narration or dub, so those two starts are disabled; these jobs need them.
const withTracks = (page: Page) =>
  page.route('**/api/workflow/dramas/1/progress', async (route) => {
    const resp = await route.fetch()
    await route.fulfill({ response: resp, json: { ...(await resp.json()), has_dub_track: true, has_narration_track: true } })
  })

// The seeded title has no source video and ffmpeg may be missing here; most specs need the exports enabled.
test.beforeEach(async ({ page }) => {
  await mockExportReady(page)
})

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

async function mockJob(page: Page, startPath: string, finalStatus: 'done' | 'cancelled') {
  const bodies: unknown[] = []
  let finished = false
  await page.route(`**${startPath}`, async (route) => {
    bodies.push(route.request().postDataJSON())
    await route.fulfill({ json: { job_id: 'fake-export' } })
  })
  await page.route('**/api/jobs/fake-export', async (route) => {
    await route.fulfill({ json: finished ? job(finalStatus, { finished_at: 2 }) : job('running') })
  })
  await page.route('**/api/jobs/fake-export/cancel', async (route) => {
    finished = true
    await route.fulfill({ json: { job_id: 'fake-export', cancel_requested: true, status: 'cancelled' } })
  })
  return { bodies, finish: () => (finished = true) }
}

test('with no lines, Export is disabled and links to Source (rule 22)', async ({ page }) => {
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Subtitle file')
  await expect(page.getByTestId('readiness')).toContainText('0 lines')
  await expect(page.getByRole('button', { name: 'Download SRT', exact: true })).toBeDisabled()
  const blocker = page.getByTestId('export-blocker')
  await expect(blocker).toContainText('No lines to export yet.')
  await blocker.getByRole('link', { name: 'Go to Transcribe' }).click()
  await expect(page).toHaveURL(/#\/drama\/1\/source$/)
})

test('shows readiness and generates subtitle and ASS text', async ({ page }) => {
  // The seeded drama has no lines; pretend it has some so Export is enabled.
  // The real API now refuses an empty export with a 409, so the empty-text
  // state is mocked to keep covering how the page shows it.
  await withExportLines(page)
  await withExportAss(page, 1, 'Grandmaster of Demonic Cultivation - subtitles (en).ass')
  await page.route('**/api/export/dramas/1/subtitle?*', (route) =>
    route.fulfill({ status: 200, contentType: 'text/plain; charset=utf-8', body: '' }))
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Subtitle file')
  await expect(page.getByTestId('readiness')).toContainText('3 lines')

  const srt = page.waitForResponse((r) => r.url().includes('/subtitle?') && r.status() === 200)
  await page.getByRole('button', { name: 'Download SRT', exact: true }).click()
  await srt
  await expect(page.getByTestId('export-empty')).toBeVisible()

  await page.getByLabel('Format', { exact: true }).selectOption('ass')
  await page.getByRole('button', { name: 'Download ASS', exact: true }).click()
  await expect(page.getByTestId('export-text')).toContainText('[Script Info]')
  await expect(page.getByTestId('export-download')).toHaveAttribute('download', 'Grandmaster of Demonic Cultivation - subtitles (en).ass')
})

test('Speaker names is sent for SRT and hidden for ASS', async ({ page }) => {
  await withExportLines(page)
  await page.route('**/api/export/dramas/1/subtitle?*', (route) =>
    route.fulfill({ status: 200, contentType: 'text/plain; charset=utf-8', body: '1\n00:00:01,000 --> 00:00:02,000\nWei: hi\n' }))
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Subtitle file')
  const toggle = page.getByLabel('Speaker names', { exact: true })
  await expect(toggle).not.toBeChecked()
  await toggle.check()
  const req = page.waitForRequest((r) => r.url().includes('/subtitle?'))
  await page.getByRole('button', { name: 'Download SRT', exact: true }).click()
  expect((await req).url()).toContain('speaker_names=true')
  await page.getByLabel('Format', { exact: true }).selectOption('ass')
  await expect(page.getByLabel('Speaker names', { exact: true })).toHaveCount(0)
})

test('the button names the format', async ({ page }) => {
  await withExportLines(page)
  await page.route('**/api/export/dramas/1/subtitle?*', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'text/plain; charset=utf-8',
      headers: { 'content-disposition': 'attachment; filename="Show - subtitles (en).srt"' },
      body: '1\n00:00:01,000 --> 00:00:02,000\nhi\n\n2\n00:00:03,000 --> 00:00:04,000\nyo\n',
    }))
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Subtitle file')
  await page.getByLabel('Format', { exact: true }).selectOption('vtt')
  await expect(page.getByRole('button', { name: 'Download VTT', exact: true })).toBeEnabled()
  await page.getByLabel('Format', { exact: true }).selectOption('srt')
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Download SRT', exact: true }).click()
  await download
})

test('a downloaded SRT with Chinese text starts with a UTF-8 BOM; an all-ASCII one does not', async ({ page }) => {
  await withExportLines(page)
  let body = '1\n00:00:01,000 --> 00:00:02,000\n你好\n'
  await page.route('**/api/export/dramas/1/subtitle?*', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/x-subrip',
      headers: { 'content-disposition': 'attachment; filename="Show - subtitles (zh).srt"' },
      body,
    }))
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Subtitle file')
  const saved = async () => {
    const download = page.waitForEvent('download')
    await page.getByRole('button', { name: 'Download SRT', exact: true }).click()
    const stream = await (await download).createReadStream()
    const chunks: Buffer[] = []
    for await (const chunk of stream) chunks.push(chunk as Buffer)
    return Buffer.concat(chunks)
  }
  const cjk = await saved()
  expect([...cjk.subarray(0, 3)]).toEqual([0xef, 0xbb, 0xbf])
  expect(cjk.subarray(3).toString('utf-8')).toBe(body)
  // The link under the text saves the same bytes; the text shown has no BOM.
  await expect(page.getByTestId('export-text')).toHaveText(body.trimEnd())
  body = '1\n00:00:01,000 --> 00:00:02,000\nhi\n'
  expect((await saved()).toString('utf-8')).toBe(body)
})

test('bad ASS settings are explained before any request', async ({ page }) => {
  await withExportLines(page)
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Subtitle file')
  await page.getByLabel('Format', { exact: true }).selectOption('ass')
  await page.getByText('ASS style', { exact: true }).click()
  await page.getByLabel(/^Text colour/).fill('red')
  await page.getByRole('button', { name: 'Download ASS', exact: true }).click()
  await expect(page.getByRole('alert').filter({ hasText: '#RRGGBB' })).toBeVisible()
})

test('the readiness warning links to Review checks instead of hosting flag buttons', async ({ page }) => {
  await page.route('**/api/export/dramas/1/readiness', (route) =>
    route.fulfill({ json: { drama_id: 1, total_lines: 10, zh_filled: 10, en_filled: 10, fully_translated: true, overlap_count: 2, auto_qc_issue_count: 0, dense_line_count: 1 } }))
  await page.goto('/#/drama/1/export')
  const warnings = page.getByTestId('readiness-warnings')
  await expect(page.getByTestId('readiness')).toHaveText('Audio title · all 10 lines translated')
  await expect(warnings).toContainText('2 cues overlap; both stay fully visible in ASS and VTT and are shortened in SRT. 1 dense line.')
  await expect(warnings.getByRole('link', { name: 'Open Review checks' })).toHaveCount(1)
  await expect(page.getByRole('button', { name: 'Flag overlapping lines' })).toHaveCount(0)
  await warnings.getByRole('link', { name: 'Open Review checks' }).click()
  await expect(page).toHaveURL(/#\/drama\/1\/review$/)
})

test('the readiness bar counts translated lines and says untranslated ones export empty', async ({ page }) => {
  await page.route('**/api/export/dramas/1/readiness', (route) =>
    route.fulfill({ json: { drama_id: 1, total_lines: 10, zh_filled: 10, en_filled: 4, fully_translated: false, overlap_count: 0, auto_qc_issue_count: 0, dense_line_count: 0 } }))
  await page.goto('/#/drama/1/export')
  const warnings = page.getByTestId('readiness-warnings')
  await expect(page.getByTestId('readiness')).toHaveText('Audio title · 4 of 10 lines translated')
  await expect(warnings).toContainText('Some lines are not translated yet, so English exports will have empty cues for them.')
  await expect(warnings.getByRole('link')).toHaveCount(0)
})

test('the ASS style shows at the top only when ASS is chosen', async ({ page }) => {
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Subtitle file')
  await page.getByLabel('Format', { exact: true }).selectOption('srt')
  await expect(page.getByText('ASS style', { exact: true })).toBeHidden()
  await page.getByLabel('Format', { exact: true }).selectOption('ass')
  await expect(page.getByText('ASS style', { exact: true })).toBeVisible()
})

test('Reset to defaults can be undone', async ({ page }) => {
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Subtitle file')
  const format = page.getByLabel('Format', { exact: true })
  await format.selectOption('ass')
  await page.getByRole('button', { name: 'Reset to defaults' }).click()
  await expect(format).toHaveValue('srt')
  await expect(page.getByRole('status').filter({ hasText: 'Reset.' })).toBeVisible()
  await page.getByRole('button', { name: 'Undo' }).click()
  await expect(format).toHaveValue('ass')
  await expect(page.getByRole('button', { name: 'Reset to defaults' })).toBeVisible()

  // From the keyboard: focus stays on the button, and Undo waits for as long as it does.
  await page.getByRole('button', { name: 'Reset to defaults' }).focus()
  await page.keyboard.press('Enter')
  const undo = page.getByRole('button', { name: 'Undo' })
  await expect(undo).toBeFocused()
  await page.waitForTimeout(9000)
  await expect(undo).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(page.getByRole('button', { name: 'Reset to defaults' })).toBeVisible()
})

test('a title that is not novel narration has no EPUB block', async ({ page }) => {
  await page.goto('/#/drama/1/export')
  await expect(summaryOf(page, 'Subtitle file')).toBeVisible()
  await expect(exportBlock(page, 'EPUB')).toHaveCount(0)
})

test('audiobook job can be cancelled', async ({ page }) => {
  await withTracks(page)
  await mockJob(page, '/api/export/dramas/1/audiobook', 'cancelled')
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Audiobook')
  await page.getByRole('button', { name: 'Start audiobook export' }).click()
  await expect(page.getByTestId('job-status')).toContainText('Running')
  await page.getByRole('button', { name: /^Cancel / }).click()
  await page.getByRole('button', { name: 'Confirm cancel' }).click()
  await expect(page.getByTestId('job-status')).toContainText('Cancelled')
})

test('burned-in video sends the style and offers the artifact on done', async ({ page }) => {
  const { bodies, finish } = await mockJob(page, '/api/export/dramas/1/burned-video', 'done')
  await page.route('**/api/artifacts/dramas/1/video/info', (route) =>
    route.fulfill({ json: { name: 'burned_video_1.mp4', size: 3 * 1024 * 1024, kind: 'video' } }),
  )
  await page.goto('/#/drama/1/export')
  // With SRT chosen, the ASS style sits in the burned-in video block.
  await openExportBlock(page, 'Burned-in video')
  await page.getByText('ASS style', { exact: true }).click()
  await page.getByLabel(/^Font size/).fill('48')
  await page.getByRole('button', { name: 'Start burned-in video export' }).click()
  await expect(page.getByTestId('job-status')).toContainText('Running')
  finish()
  const link = page.getByTestId('artifact-video').getByRole('link')
  await expect(link).toHaveText('Download burned_video_1.mp4')
  await expect(link).toHaveAttribute('href', /\/api\/artifacts\/dramas\/1\/video$/)
  expect(bodies[0]).toMatchObject({ field: 'en', style: { size: 48 } })
})

test('a 422 from a job start is shown as a banner', async ({ page }) => {
  await page.route('**/api/workflow/dramas/1/progress', async (route) => {
    const resp = await route.fetch()
    await route.fulfill({ response: resp, json: { ...(await resp.json()), has_narration_track: true } })
  })
  await page.route('**/api/export/dramas/1/audiobook', (route) =>
    route.fulfill({ status: 422, json: { error: { code: 'invalid_input', message: 'No narration audio yet.' } } }),
  )
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Audiobook')
  await page.getByRole('button', { name: 'Start audiobook export' }).click()
  await expect(page.getByRole('alert').filter({ hasText: 'No narration audio yet.' })).toBeVisible()
})

test('subtitle-track video sends the chosen subtitles and offers the artifact', async ({ page }) => {
  const { bodies, finish } = await mockJob(page, '/api/export/dramas/1/softsub-video', 'done')
  await page.route('**/api/artifacts/dramas/1/softsub_video/info', (route) =>
    route.fulfill({ json: { name: 'softsub_video_1.mkv', size: 1024, kind: 'softsub_video' } }),
  )
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Video with a subtitle track')
  const group = page.getByRole('group', { name: 'Video with a subtitle track' })
  await group.getByLabel('Subtitles').selectOption('bilingual')
  const format = group.getByLabel('Subtitle format', { exact: true })
  await expect(format).toHaveValue('srt')
  await format.selectOption('ass')
  await group.getByRole('button', { name: 'Help: Subtitle format' }).click()
  await expect(group).toContainText('ASS keeps overlapping lines and speaker colours.')
  await expect(group).toContainText('saved as MKV')
  await group.getByRole('button', { name: 'Start subtitle-track video export' }).click()
  await expect(group.getByTestId('job-status')).toContainText('Running')
  finish()
  const link = page.getByTestId('artifact-softsub').getByRole('link')
  await expect(link).toHaveText('Download softsub_video_1.mkv')
  await expect(link).toHaveAttribute('href', /\/api\/artifacts\/dramas\/1\/softsub_video$/)
  expect(bodies[0]).toEqual({ field: 'bilingual', subtitle_format: 'ass' })
})

test('dubbed video sends the mix choice and offers its own artifact', async ({ page }) => {
  await withTracks(page)
  const { bodies, finish } = await mockJob(page, '/api/export/dramas/1/dubbed-video', 'done')
  await page.route('**/api/artifacts/dramas/1/dubbed_video/info', (route) =>
    route.fulfill({ json: { name: 'dubbed_video_1.mp4', size: 2048, kind: 'dubbed_video' } }),
  )
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Video with the dub audio')
  const group = page.getByRole('group', { name: 'Video with the dub audio' })
  await group.getByRole('switch', { name: 'Mix the original audio in quietly underneath' }).click()
  await group.getByRole('button', { name: 'Start dubbed video export' }).click()
  await expect(group.getByTestId('job-status')).toBeVisible()
  finish()
  const link = page.getByTestId('artifact-dubbed').getByRole('link')
  await expect(link).toHaveText('Download dubbed_video_1.mp4')
  await expect(link).toHaveAttribute('href', /\/api\/artifacts\/dramas\/1\/dubbed_video$/)
  expect(bodies[0]).toEqual({ keep_original: true })
})

test('Export video sends the choices, shows progress, and offers the file and its folder', async ({ page }) => {
  await withTracks(page)
  const { bodies, finish } = await mockJob(page, '/api/export/dramas/1/export-video', 'done')
  await page.route('**/api/artifacts/dramas/1/export_video/info', (route) =>
    route.fulfill({ json: { name: 'export_video_1.mkv', size: 4096, kind: 'export_video' } }),
  )
  const opened: unknown[] = []
  await page.route('**/api/dramas/1/folder/open', (route) => {
    opened.push(route.request().postDataJSON())
    return route.fulfill({ json: { opened: true, folder: null } })
  })
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Export video')
  const group = exportBlock(page, 'Export video')
  await expect(group.getByLabel('Subtitle format', { exact: true })).toHaveCount(0)
  await group.getByLabel('File type', { exact: true }).selectOption('mkv')
  await expect(group.getByLabel('Subtitle format', { exact: true })).toHaveValue('srt')
  await group.getByLabel('Language', { exact: true }).selectOption('both')
  await expect(group.getByLabel('Plays first', { exact: true })).toHaveCount(0)
  await group.getByLabel('Dub track', { exact: true }).selectOption('add')
  await group.getByLabel('Plays first', { exact: true }).selectOption('dub')
  await group.getByRole('button', { name: 'Start video export' }).click()
  await expect(group.getByTestId('job-status')).toContainText('Running')
  await expect(group.getByTestId('job-percent')).toHaveText('50%')
  expect(bodies).toEqual([{ container: 'mkv', subtitles: 'soft', field: 'both', subtitle_format: 'srt', dub: 'add', default_audio: 'dub' }])
  finish()
  const result = page.getByTestId('artifact-export_video')
  await expect(result.getByRole('link')).toHaveText('Download export_video_1.mkv')
  await expect(result.getByRole('link')).toHaveAttribute('href', /\/api\/artifacts\/dramas\/1\/export_video$/)
  await result.getByRole('button', { name: 'Open folder' }).click()
  await expect.poll(() => opened).toEqual([{ export: 'export_video' }])
})

test('Export video: burning in says it takes a while, sends the ASS style, can be cancelled and is remembered', async ({ page }) => {
  const { bodies } = await mockJob(page, '/api/export/dramas/1/export-video', 'cancelled')
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Export video')
  const group = exportBlock(page, 'Export video')
  // The title has no dub, so the form doesn't ask about one.
  await expect(group.getByLabel('Dub track', { exact: true })).toHaveCount(0)
  await expect(group.getByText('ASS style', { exact: true })).toHaveCount(0)
  await group.getByLabel('Language', { exact: true }).selectOption('both')
  await group.getByLabel('Subtitles', { exact: true }).selectOption('burned')
  await expect(group.getByLabel('Language', { exact: true })).toHaveValue('en')
  await expect(group).toContainText('Burning in re-encodes the video and takes a while.')
  await group.getByText('ASS style', { exact: true }).click()
  await group.getByLabel(/^Font size/).fill('5')
  await group.getByRole('button', { name: 'Start video export' }).click()
  await expect(group.getByRole('alert')).toContainText('Font size must be a whole number')
  expect(bodies).toEqual([])
  await group.getByLabel(/^Font size/).fill('48')
  await group.getByRole('button', { name: 'Start video export' }).click()
  await expect(group.getByTestId('job-status')).toContainText('Running')
  expect(bodies).toHaveLength(1)
  expect(bodies[0]).toMatchObject({ container: 'mp4', subtitles: 'burned', field: 'en', dub: 'none', ass: { style: { size: 48 } } })
  await group.getByRole('button', { name: /^Cancel / }).click()
  await page.getByRole('button', { name: 'Confirm cancel' }).click()
  await expect(group.getByTestId('job-status')).toContainText('Cancelled')

  await page.reload()
  await openExportBlock(page, 'Export video')
  await expect(group.getByLabel('Subtitles', { exact: true })).toHaveValue('burned')
  await group.getByLabel('Subtitles', { exact: true }).selectOption('soft')
  await expect(group.getByLabel('Language', { exact: true })).toHaveValue('both')
})

test('the shared ASS style offers Reading line and Karaoke while any export using it has source text', async ({ page }) => {
  const group = exportBlock(page, 'Export video')
  // Opening one block folds the other.
  const setFileLanguage = async (language: 'en' | 'zh') => {
    await openExportBlock(page, 'Subtitle file')
    await exportBlock(page, 'Subtitle file').getByLabel('Language', { exact: true }).selectOption(language)
    await openExportBlock(page, 'Export video')
  }
  await page.goto('/#/drama/1/export')
  await setFileLanguage('zh')
  await group.getByLabel('Subtitles', { exact: true }).selectOption('burned')
  await group.getByText('ASS style', { exact: true }).click()
  const sourceOnly = group.getByRole('switch', { name: /^(Reading line|Karaoke)$/ })
  // Burned-in video takes the Subtitle file's language, so an Export video in English must not hide them.
  await expect(group.getByLabel('Language', { exact: true })).toHaveValue('en')
  await expect(sourceOnly).toHaveCount(2)

  await setFileLanguage('en')
  await expect(group.getByRole('switch', { name: 'Colour each speaker' })).toBeVisible()
  await expect(sourceOnly).toHaveCount(0)
  await group.getByLabel('Language', { exact: true }).selectOption('zh')
  await expect(sourceOnly).toHaveCount(2)
})

test('mark as exported posts once and shows the new status', async ({ page }) => {
  let posts = 0
  await page.route('**/api/export/dramas/1/mark-exported', (route) => {
    posts++
    return route.fulfill({ json: { drama_id: 1, status: 'exported' } })
  })
  await page.goto('/#/drama/1/export')
  await page.getByRole('button', { name: 'Mark as exported' }).click()
  await expect(page.getByTestId('mark-exported')).toContainText('marked as exported')
  expect(posts).toBe(1)
})

async function exportAss(page: Page, noCopy: boolean) {
  await page.addInitScript((refuseExec) => {
    // Plain http on a LAN address: no async clipboard API.
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
    if (refuseExec) document.execCommand = () => false
  }, noCopy)
  await withExportLines(page)
  await withExportAss(page)
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Subtitle file')
  await page.getByLabel('Format', { exact: true }).selectOption('ass')
  // The style options arrive after the page paints; Export before then is refused.
  await expect(page.getByText('ASS style', { exact: true })).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
  await page.getByRole('button', { name: 'Download ASS', exact: true }).click()
  await expect(page.getByTestId('export-text')).toContainText('[Script Info]')
}

test('Copy works without the async clipboard API (plain http on a LAN address)', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  await exportAss(page, false)
  await page.getByRole('button', { name: 'Copy', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Copied.' })).toBeVisible()
  expect(errors).toEqual([])
})

test('when nothing can copy, Copy selects the text and says so', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  await exportAss(page, true)
  await page.getByRole('button', { name: 'Copy', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: "Couldn't copy automatically. The text below is selected" }))
    .toBeVisible()
  const selected = await page.evaluate(() => window.getSelection()?.toString() ?? '')
  expect(selected).toContain('[Script Info]')
  expect(errors).toEqual([])
})

test.describe('export blocks fold under their headings', () => {
  test('the title kind decides which block leads and starts open', async ({ page }) => {
    // With a narration and a dub every audio export can run, so the one that leads is the one that opens.
    await withTracks(page)
    await page.goto('/#/drama/1/export')
    await expect(page.getByText('Audio title')).toBeVisible()
    await expectOpen(page, { [FIRST_OPEN.audio]: true, 'Export video': false, 'Subtitle file': false })
    await page.goto('/#/drama/3/export')
    await expect(page.getByText('Video title')).toBeVisible()
    await expectOpen(page, { [FIRST_OPEN.video]: true, 'Burned-in video': false, 'Subtitle file': false })
    await expect(page.getByRole('button', { name: 'Start video export' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Start audiobook export' })).toBeHidden()
  })

  test('novel and subtitle-only titles lead with their own block', async ({ page }) => {
    await page.goto('/#/drama/2/export')
    await expect(page.getByTestId('readiness')).toContainText('Novel ·')
    await expect(page.locator('.export-block').first()).toHaveAttribute('aria-label', FIRST_OPEN.novel)
    // Audiobook cannot run on the seeded novel, so the first block that can starts open.
    await expectOpen(page, { [SEEDED_OPEN.novel]: true, [FIRST_OPEN.novel]: false })
    await asMediaType(page, 'other')
    await page.goto('/#/drama/1/export')
    await expect(page.getByTestId('readiness')).toContainText('Subtitle-only title ·')
    await expectOpen(page, { [FIRST_OPEN.subtitle]: true })
  })

  test('only the exports that fit the title kind are listed', async ({ page }) => {
    await page.goto('/#/drama/3/export')
    for (const title of ['Export video', 'Video with a subtitle track', 'Burned-in video', 'Video with the dub audio', 'Subtitle file']) {
      await expect(exportBlock(page, title)).toHaveCount(1)
    }
    for (const title of ['Audiobook', 'EPUB']) await expect(exportBlock(page, title)).toHaveCount(0)
    await page.goto('/#/drama/2/export')
    await expect(exportBlock(page, 'Subtitle file')).toHaveCount(1)
    await expect(exportBlock(page, 'EPUB')).toHaveCount(0)
  })

  test('Enter and Space on the focused heading fold and unfold it', async ({ page }) => {
    await page.goto('/#/drama/1/export')
    const summary = summaryOf(page, 'Video with the dub audio')
    await summary.focus()
    await page.keyboard.press('Enter')
    await expectOpen(page, { 'Video with the dub audio': true })
    await expect(page.getByText('Replaces the video\'s sound')).toBeVisible()
    await page.keyboard.press('Space')
    await expectOpen(page, { 'Video with the dub audio': false })
  })

  test('the last block opened is remembered per title kind', async ({ page }) => {
    await page.goto('/#/drama/3/export')
    await openExportBlock(page, 'Burned-in video')
    await expectOpen(page, { 'Burned-in video': true, [FIRST_OPEN.video]: false })
    await page.reload()
    await expectOpen(page, { 'Burned-in video': true, [FIRST_OPEN.video]: false })
    // Another kind keeps its own default.
    await page.goto('/#/drama/1/export')
    await expectOpen(page, { [SEEDED_OPEN.audio]: true, 'Burned-in video': false })
  })

  test('a block that cannot run is passed over for the first one that can, in Full and in Simple', async ({ page }) => {
    // The seeded audio drama has no narration or dub, so Audiobook and the dub video cannot run.
    await page.goto('/#/drama/1/export')
    await expectOpen(page, { 'Export video': true, Audiobook: false })
    await mockExportReady(page, { hasSourceVideo: false })
    await page.reload()
    await expect(exportBlock(page, 'Subtitle file')).toBeVisible()
    for (const title of ['Export video', 'Video with a subtitle track']) await expect(exportBlock(page, title)).toHaveCount(0)
    await expectOpen(page, { 'Subtitle file': true, Audiobook: false })
    await page.addInitScript(() => localStorage.setItem('baihe.pref.title.view', '"simple"'))
    await page.reload()
    await expect(exportBlock(page, 'Audiobook')).toHaveCount(0)
    await expect(exportBlock(page, 'Subtitle file')).toHaveClass(/export-choice-main/)
  })

  test('works with storage blocked: the defaults still hold', async ({ page }) => {
    // Everything is blocked but the title view: Simple would leave the video blocks out of the page, and this test is about the folds.
    await page.addInitScript(() => {
      const blocked = () => { throw new Error('blocked') }
      Object.defineProperty(window, 'localStorage', {
        get: () => ({ getItem: (k: string) => (k === 'baihe.pref.title.view' ? '"full"' : blocked()), setItem: blocked, removeItem: blocked }),
      })
    })
    await page.goto('/#/drama/3/export')
    await expectOpen(page, { [FIRST_OPEN.video]: true })
    await openExportBlock(page, 'Burned-in video')
    await expectOpen(page, { 'Burned-in video': true, [FIRST_OPEN.video]: false })
  })

  test('a running job and its download link stay visible while the block is folded', async ({ page }) => {
    const { finish } = await mockSoftsubRun(page, 3)
    await page.goto('/#/drama/3/export')
    await openExportBlock(page, 'Video with a subtitle track')
    const group = exportBlock(page, 'Video with a subtitle track')
    await group.getByRole('button', { name: 'Start subtitle-track video export' }).click()
    await expect(group.getByTestId('job-status')).toContainText('Running')
    await summaryOf(page, 'Video with a subtitle track').click()
    await expectOpen(page, { 'Video with a subtitle track': false })
    await expect(group.getByRole('button', { name: 'Start subtitle-track video export' })).toBeHidden()
    await expect(group.getByTestId('job-status')).toContainText('Running')
    finish()
    await expect(page.getByTestId('artifact-softsub').getByRole('link')).toHaveText('Download softsub_video_1.mkv')
  })

  test('an unavailable export is disabled with a one-line reason, also while folded', async ({ page }) => {
    await mockExportReady(page, { hasSourceVideo: false, ffmpeg: false })
    await page.goto('/#/drama/3/export')
    await expect(summaryOf(page, 'Burned-in video')).toContainText('No source video yet. Add one in Transcribe.')
    await openExportBlock(page, 'Burned-in video')
    await expect(exportBlock(page, 'Burned-in video').getByRole('button', { name: 'Start burned-in video export' })).toBeDisabled()
    // ffmpeg missing: the one Install action is offered beside the reasons.
    await expect(page.getByText('Not found. Baihe needs it to read audio and video.')).toBeVisible()
    await mockExportReady(page, { hasSourceVideo: true, ffmpeg: false })
    await page.reload()
    await expect(summaryOf(page, 'Video with a subtitle track')).toBeVisible()
    await openExportBlock(page, 'Video with a subtitle track')
    await expect(exportBlock(page, 'Video with a subtitle track')).toContainText('ffmpeg is not installed.')
    await expect(exportBlock(page, 'Video with a subtitle track').getByRole('button', { name: 'Start subtitle-track video export' })).toBeDisabled()
  })
})

test('a double-clicked Export asks the server once, and a response for the old format is dropped', async ({ page }) => {
  await withExportLines(page)
  const urls: string[] = []
  await page.route('**/api/export/dramas/1/subtitle?*', async (route) => {
    urls.push(route.request().url())
    await new Promise((r) => setTimeout(r, 400))
    await route.fulfill({ json: { text: '1\n00:00:01,000 --> 00:00:02,000\nhi\n', filename: 'x.srt' } })
  })
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Subtitle file')
  await expect(page.getByTestId('readiness')).toContainText('3 lines')
  const button = page.getByRole('button', { name: 'Download SRT', exact: true })
  await button.dblclick()
  await expect(page.getByTestId('export-text')).toBeVisible()
  expect(urls).toHaveLength(1)

})

test('switching format while an export is in flight drops the old response', async ({ page }) => {
  await withExportLines(page)
  await page.route('**/api/export/dramas/1/subtitle?*', async (route) => {
    await new Promise((r) => setTimeout(r, 400))
    await route.fulfill({ json: { text: '1\n00:00:01,000 --> 00:00:02,000\nhi\n', filename: 'x.srt' } })
  })
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Subtitle file')
  await expect(page.getByTestId('readiness')).toContainText('3 lines')
  const served = page.waitForResponse('**/api/export/dramas/1/subtitle?*')
  await page.getByRole('button', { name: 'Download SRT', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Exporting...' })).toBeDisabled()
  await page.getByLabel('Format', { exact: true }).selectOption('ass')
  await expect(page.getByRole('button', { name: 'Download ASS', exact: true })).toBeEnabled()
  // The slow SRT answer has to land before "no text shown" means anything.
  await served
  await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))))
  await expect(page.getByTestId('export-text')).toHaveCount(0)
})

test('burned-in video is off with a reason when FFmpeg was built without libass, but subtitle-track video still works', async ({ page }) => {
  await page.route('**/api/setup/readiness', (route) => route.fulfill({ json: { ffmpeg: true, ffmpeg_libass: false } }))
  await page.goto('/#/drama/1/export')
  await openExportBlock(page, 'Burned-in video')
  const burned = exportBlock(page, 'Burned-in video')
  await expect(burned.getByRole('button', { name: 'Start burned-in video export' })).toBeDisabled()
  await expect(burned.getByTestId('needs-libass')).toContainText('built without libass')
  await expect(burned.getByRole('button', { name: 'Check again' })).toBeVisible()
  await openExportBlock(page, 'Video with a subtitle track')
  await expect(exportBlock(page, 'Video with a subtitle track').getByRole('button', { name: 'Start subtitle-track video export' })).toBeEnabled()
  // Export video does both, so only the burned-in choice is held back.
  await openExportBlock(page, 'Export video')
  const both = exportBlock(page, 'Export video')
  await expect(both.getByRole('button', { name: 'Start video export' })).toBeEnabled()
  await both.getByLabel('Subtitles', { exact: true }).selectOption('burned')
  await expect(both.getByRole('button', { name: 'Start video export' })).toBeDisabled()
  await expect(both.getByTestId('needs-libass')).toContainText('built without libass')
})

