import { expect as baseExpect, test, type Page } from '@playwright/test'

import { json } from './mockHelpers'
import { isUsagePing } from './usagePing'

// Workspace Source stage, "From a URL" (R5; a remote viewer queues it on the PC). Drama reads come from
// the seeded API; the download, its job and the media status are mocked,
// and any other write is aborted and recorded (must stay empty).
const expect = baseExpect.configure({ timeout: 15_000 })

async function mockUrlDownload(page: Page, opts: { local?: boolean; hasAudio?: boolean; hasSourceVideo?: boolean; hardsub?: boolean; refuseFirst?: boolean } = {}) {
  const s = { bodies: [] as unknown[], unmocked: [] as string[], job: 'none' as 'none' | 'running' | 'done' }
  // Guard: every non-GET API call nothing below mocks is aborted; GETs go to the seeded API.
  await page.route(/\/api\//, (route) => {
    if (isUsagePing(route.request())) return route.fulfill({ status: 204 })
    if (route.request().method() === 'GET') return route.continue()
    s.unmocked.push(`${route.request().method()} ${route.request().url()}`)
    return route.abort()
  })
  if (opts.local !== undefined) {
    await page.route(/\/api\/meta$/, (route) => json(route, { app: 'Baihe Studio', api_version: '0.1', environment: 'test', local: opts.local }))
  }
  await page.route(/\/api\/media\/dramas\/1\/status$/, (route) =>
    json(route, { drama_id: 1, has_audio: !!opts.hasAudio, has_source_video: !!opts.hasSourceVideo, reads_burned_in_subtitles: !!opts.hardsub, upload_max_mb: 2048 }),
  )
  // Read-only (ffprobe) for the Transcribe time estimate (D04); a POST, so mocked here.
  await page.route(/\/api\/metadata\/dramas\/1\/analyze-media$/, (route) =>
    json(route, { drama_id: 1, duration_seconds: 600, has_video: false, has_audio: true, audio_track_count: 1, sample_rate: 44100 }),
  )
  await page.route(/\/api\/media\/dramas\/1\/download-url$/, (route) => {
    s.bodies.push(route.request().postDataJSON())
    s.job = 'running'
    return json(route, { job_id: 'urlmedia_1' })
  })
  await page.route(/\/api\/jobs\/urlmedia_1$/, (route) => {
    if (s.job === 'none') return json(route, { error: { code: 'not_found', message: 'No such job.' } }, 404)
    if (opts.refuseFirst && s.bodies.length === 1) {
      return json(route, {
        job_id: 'urlmedia_1', status: 'error', progress: 0.02, message: '', description: null, gpu_touching: false,
        error: 'RuntimeError: This video is 7 h 42 m; the limit is 6 h. It needs about 4.9 GB of free disk. Download only part of it, or all of it anyway.',
        started_at: 1, finished_at: 2, updated_at: 1, outcome: 'failed',
        result: { kind: 'url_media', failed_reason: 'too_long' },
      })
    }
    const running = s.job === 'running'
    if (running) s.job = 'done'
    return json(route, {
      job_id: 'urlmedia_1', status: running ? 'running' : 'done', progress: running ? 0.3 : 1,
      message: running ? 'Downloading…' : 'Downloaded.', error: null, description: null, gpu_touching: false,
      started_at: 1, finished_at: running ? null : 2, updated_at: 1, outcome: running ? null : 'ok',
    })
  })
  return s
}

test('From a URL: toggle, checks, download starts the urlmedia job', async ({ page }) => {
  const s = await mockUrlDownload(page, { hasAudio: true })
  await page.goto('/#/drama/1/source')
  await expect(page.getByTestId('media-status')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Choose a file' })).toBeVisible()

  await page.getByRole('radio', { name: 'From a URL' }).check()
  await expect(page.getByLabel('Audio or video file')).toHaveCount(0)
  const link = page.getByRole('textbox', { name: 'Video or audio link' })
  const download = page.getByRole('button', { name: 'Download', exact: true })
  await link.fill('ftp://x.example/a')
  await expect(page.getByText('Enter a link that starts with http:// or https://.')).toBeVisible()
  await expect(download).toBeDisabled()
  await link.fill('https://video.example/watch?v=1')
  // A video page link: audio only starts off. The drama has audio, so replacing needs a tick.
  await expect(page.getByRole('switch', { name: 'Audio only' })).not.toBeChecked()
  await expect(page.getByText('Still needed: tick “Replace the current audio”.')).toBeVisible()
  await page.getByRole('checkbox', { name: 'Replace the current audio' }).check()
  // 1080p is the default; a chosen quality is sent as the tallest picture to keep.
  await expect(page.getByTestId('url-video-quality')).toHaveValue('1080')
  await page.getByTestId('url-video-quality').selectOption('720')
  await download.click()
  await expect.poll(() => s.bodies).toEqual([{ url: 'https://video.example/watch?v=1', audio_only: false, confirm_replace_audio: true, max_height: 720 }])
  await expect(page.getByTestId('job-status')).toContainText('Done')

  // The choice is remembered.
  await page.reload()
  await expect(page.getByRole('radio', { name: 'From a URL' })).toBeChecked()
  expect(s.unmocked).toEqual([])
})

test('From a URL: download the same video again keeps the lines and needs no Replace tick', async ({ page }) => {
  const s = await mockUrlDownload(page, { hasAudio: true, hasSourceVideo: true })
  await page.goto('/#/drama/1/source')
  await page.getByRole('radio', { name: 'From a URL' }).check()
  await page.getByRole('checkbox', { name: 'Download the same video again (keeps the lines)' }).check()
  await expect(page.getByTestId('url-keep-lines')).toContainText("the title's transcription and translation stay")
  await expect(page.getByRole('checkbox', { name: 'Replace the current audio' })).toHaveCount(0)
  // The link may stay empty: the server uses the title's own link.
  await page.getByRole('textbox', { name: 'Video or audio link' }).fill('')
  await page.getByTestId('url-video-quality').selectOption('2160')
  await page.getByRole('button', { name: 'Download', exact: true }).click()
  await expect.poll(() => s.bodies).toEqual([{ url: '', audio_only: false, confirm_replace_audio: false, keep_lines: true, max_height: 2160 }])
  expect(s.unmocked).toEqual([])
})

test('From a URL: Enter that confirms an IME word does not start the download', async ({ page }) => {
  const s = await mockUrlDownload(page)
  await page.goto('/#/drama/1/source')
  await page.getByRole('radio', { name: 'From a URL' }).check()
  const link = page.getByRole('textbox', { name: 'Video or audio link' })
  await link.fill('https://video.example/watch?v=1')
  await link.dispatchEvent('keydown', { key: 'Enter', code: 'Enter', isComposing: true, bubbles: true })
  await link.dispatchEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 229, bubbles: true })
  await page.evaluate(() => new Promise((r) => setTimeout(r, 200)))
  expect(s.bodies).toEqual([])
  await link.press('Enter')
  await expect.poll(() => s.bodies).toHaveLength(1)
})

test('From a URL: audio only over a video says the video is set aside', async ({ page }) => {
  const s = await mockUrlDownload(page, { hasAudio: true, hasSourceVideo: true })
  await page.goto('/#/drama/1/source')
  await expect(page.getByTestId('media-status')).toContainText('Source video attached')
  await page.getByRole('radio', { name: 'From a URL' }).check()
  const note = page.getByTestId('url-sets-video-aside')
  await expect(page.getByRole('switch', { name: 'Audio only' })).not.toBeChecked()
  await expect(note).toHaveCount(0)
  await page.getByRole('switch', { name: 'Audio only' }).click()
  await expect(note).toContainText('This link will give audio only, so it also sets the current video aside')
  expect(s.unmocked).toEqual([])
})

test('From a URL: a direct audio link with Audio only off still says the video is set aside', async ({ page }) => {
  const s = await mockUrlDownload(page, { hasAudio: true, hasSourceVideo: true })
  await page.goto('/#/drama/1/source')
  await page.getByRole('radio', { name: 'From a URL' }).check()
  const note = page.getByTestId('url-sets-video-aside')
  const link = page.getByRole('textbox', { name: 'Video or audio link' })
  await expect(page.getByRole('switch', { name: 'Audio only' })).not.toBeChecked()
  await expect(page.getByText('Keeps the video too and extracts its audio.')).toBeVisible()

  await link.fill('https://host.example/media/x.MP3?sig=1')
  await expect(note).toContainText('sets the current video aside')
  await expect(page.getByText('Keeps just the audio track.')).toBeVisible()
  await expect(page.getByText('Keeps the video too')).toHaveCount(0)

  // A video file or a page link keeps the video.
  await link.fill('https://host.example/media/x.mp4')
  await expect(note).toHaveCount(0)
  await link.fill('https://host.example/watch?v=x.mp3')
  await expect(note).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})

test('From a URL: the note says when it also leaves reading burned-in subtitles', async ({ page }) => {
  const s = await mockUrlDownload(page, { hasAudio: true, hasSourceVideo: true, hardsub: true })
  await page.goto('/#/drama/1/source')
  await page.getByRole('radio', { name: 'From a URL' }).check()
  await page.getByRole('switch', { name: 'Audio only' }).click()
  await expect(page.getByTestId('url-sets-video-aside')).toContainText(
    'switches this title from reading burned-in subtitles to transcribing the audio',
  )
  expect(s.unmocked).toEqual([])
})

test('From a URL on a remote viewer: queues the download on the PC and shows its progress', async ({ page }) => {
  const s = await mockUrlDownload(page, { local: false })
  await page.goto('/#/drama/1/source')
  await expect(page.getByTestId('media-status')).toBeVisible()
  await page.getByRole('radio', { name: 'From a URL' }).check()
  await page.getByRole('textbox', { name: 'Video or audio link' }).fill('https://video.example/watch?v=remote')
  await page.getByRole('button', { name: 'Download', exact: true }).click()
  await expect.poll(() => s.bodies.length).toBe(1)
  expect(s.bodies[0]).toEqual({ url: 'https://video.example/watch?v=remote', audio_only: false, confirm_replace_audio: false, max_height: 1080 })
  await expect(page.getByText('Downloaded.')).toBeVisible()
  expect(s.unmocked).toEqual([])
})

test('From a URL: a refused long video offers a part or Download anyway', async ({ page }) => {
  const s = await mockUrlDownload(page, { refuseFirst: true })
  await page.goto('/#/drama/1/source')
  await page.getByRole('radio', { name: 'From a URL' }).check()
  await page.getByRole('textbox', { name: 'Video or audio link' }).fill('https://video.example/watch?v=long')
  await page.getByRole('button', { name: 'Download', exact: true }).click()
  await expect(page.getByTestId('url-download-long')).toBeVisible()
  await page.getByRole('button', { name: 'Download only part' }).click()
  await expect(page.getByLabel('Part start (h:mm:ss)')).toBeFocused()
  await page.getByRole('button', { name: 'Download anyway' }).click()
  await expect.poll(() => s.bodies.length).toBe(2)
  expect(s.bodies[1]).toEqual({ url: 'https://video.example/watch?v=long', audio_only: false, confirm_replace_audio: false, allow_long: true, max_height: 1080 })
  await expect(page.getByTestId('url-download-long')).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})

test('From a URL in the Guided view: "Download only part" brings up the part times', async ({ page }) => {
  await mockUrlDownload(page, { refuseFirst: true })
  await page.addInitScript(() => localStorage.setItem('baihe.pref.title.view', '"simple"'))
  await page.goto('/#/drama/1/source')
  await page.getByRole('radio', { name: 'From a URL' }).check()
  await page.getByRole('textbox', { name: 'Video or audio link' }).fill('https://video.example/watch?v=long')
  await page.getByRole('button', { name: 'Download', exact: true }).click()
  await expect(page.getByLabel('Part start (h:mm:ss)')).toHaveCount(0)
  await page.getByRole('button', { name: 'Download only part' }).click()
  await expect(page.getByLabel('Part start (h:mm:ss)')).toBeFocused()
})

test('From a URL: Only this part sends the times and says subtitles start at 0', async ({ page }) => {
  const s = await mockUrlDownload(page)
  await page.goto('/#/drama/1/source')
  await page.getByRole('radio', { name: 'From a URL' }).check()
  await page.getByRole('textbox', { name: 'Video or audio link' }).fill('https://video.example/watch?v=part')
  await expect(page.getByTestId('url-part-offset')).toHaveCount(0)
  const download = page.getByRole('button', { name: 'Download', exact: true })
  await page.getByLabel('Part start (h:mm:ss)').fill('1:xx')
  await expect(page.getByText('Write the times like 1:02:30')).toBeVisible()
  await expect(download).toBeDisabled()
  await page.getByLabel('Part start (h:mm:ss)').fill('1:00:00')
  await page.getByLabel('Part end (h:mm:ss)').fill('1:30:00')
  await expect(page.getByTestId('url-part-offset')).toContainText('start at 0:00')
  await page.getByRole('checkbox', { name: 'Exact cuts' }).check()
  await download.click()
  await expect.poll(() => s.bodies).toEqual([{
    url: 'https://video.example/watch?v=part', audio_only: false, confirm_replace_audio: false,
    max_height: 1080, part_start: '1:00:00', part_end: '1:30:00', exact_cuts: true,
  }])
  expect(s.unmocked).toEqual([])
})
