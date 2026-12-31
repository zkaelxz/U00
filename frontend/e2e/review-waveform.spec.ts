import { execFileSync } from 'node:child_process'
import path from 'node:path'

import { expect, test, type Page } from '@playwright/test'
import { e2eLibraryDir } from './e2eLibrary'
import { openWaveform, waveformTool } from './reviewToolbar'

// The Review waveform: peaks come from a mocked route (no ffmpeg, no audio
// decoding), lines and the edge edits go to the real seeded API.

const repoRoot = path.resolve(process.cwd(), '..')
const libraryDir = e2eLibraryDir(repoRoot)

function python(code: string) {
  execFileSync(process.env.PYTHON ?? 'python', ['-c', `import db\ndb.configure_library_dir(${JSON.stringify(libraryDir)})\n${code}`], { cwd: repoRoot })
}

test.afterEach(() => {
  python('db.update_drama(3, source_video_filename=None)')
})

test.beforeEach(() => {
  python(`
import os, wave, struct, math
from core import Line
p = os.path.join(db.drama_dir(3), 'e2e.wav')
with wave.open(p, 'wb') as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
    w.writeframes(b''.join(struct.pack('<h', int(2000 * math.sin(i / 6))) for i in range(8000 * 12)))
db.update_drama(3, audio_filename='e2e.wav', source_video_filename=None)
db.save_lines(3, [Line(idx=0, start=1.0, end=2.0, zh='一', en='One'),
                  Line(idx=1, start=3.0, end=4.0, zh='二', en='Two'),
                  Line(idx=2, start=5.0, end=6.0, zh='三', en='Three')])
`)
})

async function open(page: Page, busyFirst = 0) {
  const peakCalls: string[] = []
  await page.route('**/api/media/dramas/3/peaks*', async (route) => {
    const u = new URL(route.request().url())
    peakCalls.push(u.search)
    if (peakCalls.length <= busyFirst) {
      await route.fulfill({ status: 429, json: { error: { code: 'rate_limited', message: 'The waveform is busy. Try again in a moment.' } } })
      return
    }
    const n = Number(u.searchParams.get('buckets'))
    await route.fulfill({
      json: { start: Number(u.searchParams.get('start')), end: Number(u.searchParams.get('end')), buckets: n, peaks: Array.from({ length: n }, (_, i) => (i % 7) * 30) },
    })
  })
  await page.goto('/#/drama/3/review')
  await openWaveform(page)
  const ids: number[] = (await (await page.request.get('/api/review/dramas/3/lines?page=1&page_size=50&only=all')).json()).lines.map((l: { id: number }) => l.id)
  return { peakCalls, ids }
}

async function lineTimes(page: Page) {
  const body = await (await page.request.get('/api/review/dramas/3/lines?page=1&page_size=50&only=all')).json()
  return body.lines.map((l: { start: number; end: number }) => [l.start, l.end])
}

// The timeline maps the visible window across the box, so a time is a pixel.
async function xOf(page: Page, seconds: number) {
  // The waveform scrolls with the page on a short screen: park it at the bottom edge, clear of the pinned bars.
  await page.getByTestId('wave-box').evaluate((el) => el.scrollIntoView({ block: 'end' }))
  const box = (await page.getByTestId('wave-box').boundingBox())!
  const [from, to] = (await page.getByTestId('wave-range').innerText()).split('–').map((t) => {
    const [m, s] = t.trim().split(':')
    return Number(m) * 60 + Number(s)
  })
  return { x: box.x + ((seconds - from) / (to - from)) * box.width, y: box.y + box.height / 2 }
}

test('draws neighbouring cues around the active line and asks for its window', async ({ page }) => {
  const { peakCalls, ids } = await open(page)
  await page.getByTestId(`line-${ids[1]}`).click()
  await expect(page.getByTestId('wave-cue-active')).toHaveCount(1)
  await expect(page.getByTestId('wave-cue')).toHaveCount(2)
  await expect(page.getByTestId('wave-handle-start')).toBeVisible()
  await expect.poll(() => peakCalls.length).toBeGreaterThan(0)
  expect(peakCalls[peakCalls.length - 1]).toMatch(/start=\d.*&end=\d.*&buckets=\d+/)
})

test('dragging an edge saves it, and stops at the next line instead of overlapping it', async ({ page }) => {
  const { ids } = await open(page)
  await page.getByTestId(`line-${ids[1]}`).click()
  const end = page.getByTestId('wave-handle-end')
  await expect(end).toBeVisible()

  // 4.0 -> 4.5: inside the gap, saved as dragged (to the pixel).
  let from = await xOf(page, 4)
  let to = await xOf(page, 4.5)
  await page.mouse.move(from.x, from.y)
  await page.mouse.down()
  await page.mouse.move(to.x, to.y, { steps: 5 })
  await page.mouse.up()
  await expect.poll(async () => (await lineTimes(page))[1][1]).toBeGreaterThan(4.3)
  const [, e1] = (await lineTimes(page))[1]
  expect(e1).toBeLessThan(4.7)

  // Far past the next line's start (5.0): held at 5.0.
  from = await xOf(page, e1)
  to = await xOf(page, 5.8)
  await page.mouse.move(from.x, from.y)
  await page.mouse.down()
  await page.mouse.move(to.x, to.y, { steps: 5 })
  await page.mouse.up()
  await expect.poll(async () => (await lineTimes(page))[1][1]).toBe(5)
  expect((await lineTimes(page))[2]).toEqual([5, 6])
})

test('found shot changes show as ticks and an edge dragged near one lands on it', async ({ page }) => {
  const { ids } = await open(page)
  await page.route('**/api/media/dramas/3/shot-changes*', (route) => {
    const u = new URL(route.request().url())
    return route.fulfill({ json: { start: Number(u.searchParams.get('start')), end: Number(u.searchParams.get('end')), cuts: [4.4] } })
  })
  await page.getByTestId(`line-${ids[1]}`).click()
  await (await waveformTool(page, 'Find shot changes')).click()
  await expect(page.getByTestId('wave-cut')).toHaveCount(1)
  const from = await xOf(page, 4)
  const to = await xOf(page, 4.43)
  await page.mouse.move(from.x, from.y)
  await page.mouse.down()
  await page.mouse.move(to.x, to.y, { steps: 5 })
  await page.mouse.up()
  await expect.poll(async () => (await lineTimes(page))[1][1]).toBe(4.4)

  // "." steps the playhead to the next found cut.
  await page.getByTestId(`line-${ids[0]}`).click()
  await page.keyboard.press('.')
  await expect(page.getByTestId('player-time')).toContainText('0:04.4')
})

test('arrow keys nudge a focused edge; start never reaches end', async ({ page }) => {
  const { ids } = await open(page)
  await page.getByTestId(`line-${ids[1]}`).click()
  const start = page.getByTestId('wave-handle-start')
  await start.focus()
  await page.keyboard.press('ArrowRight')
  await expect.poll(async () => (await lineTimes(page))[1][0]).toBe(3.05)
  for (let i = 0; i < 4; i += 1) await page.keyboard.press('Shift+ArrowRight')
  // 3.05 + 4 x 0.5 would pass the end (4.0): it stops 0.1 s short.
  await expect.poll(async () => (await lineTimes(page))[1][0]).toBe(3.9)
})

test('an edit queued behind a slow save goes to its own line after switching lines', async ({ page }) => {
  const { ids } = await open(page)
  let release!: () => void
  const gate = new Promise<void>((r) => { release = r })
  let first = true
  await page.route('**/api/lines/dramas/3/lines/*', async (route) => {
    if (route.request().method() === 'POST' && first && /"(start|end)"/.test(route.request().postData() ?? '')) {
      first = false
      await gate
    }
    await route.continue()
  })
  await page.getByTestId(`line-${ids[1]}`).click()
  await page.getByTestId('wave-handle-end').focus()
  await page.keyboard.press('ArrowRight')
  await page.getByTestId(`line-${ids[2]}`).click()
  await expect(page.getByRole('slider', { name: 'Line #3 start' })).toBeVisible()
  await page.getByTestId('wave-handle-start').focus()
  await page.keyboard.press('ArrowLeft')
  release()
  await expect.poll(async () => (await lineTimes(page))[2][0]).toBe(4.95)
  expect((await lineTimes(page))[1]).toEqual([3, 4.05])
})

test('clicking the waveform seeks the player', async ({ page }) => {
  const { ids } = await open(page)
  await page.getByTestId(`line-${ids[1]}`).click()
  const at = await xOf(page, 3.5)
  await page.mouse.click(at.x, at.y)
  await expect(page.getByTestId('player-time')).toContainText('0:03.')
})

test('zoom changes the visible window', async ({ page }) => {
  await open(page)
  const before = await page.getByTestId('wave-range').innerText()
  await page.getByRole('button', { name: 'Zoom in' }).click()
  await expect(page.getByTestId('wave-range')).not.toHaveText(before)
})

test('a busy server is retried without an error note', async ({ page }) => {
  const { peakCalls } = await open(page, 2)
  await expect.poll(() => peakCalls.length).toBeGreaterThanOrEqual(3)
  await expect(page.getByText('The waveform isn’t available for this audio.')).toHaveCount(0)
})

test('can be hidden', async ({ page }) => {
  await open(page)
  const toggle = page.getByRole('button', { name: 'Waveform', exact: true })
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
  await toggle.click()
  await expect(page.getByRole('group', { name: 'Waveform' })).toHaveCount(0)
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
})

test('Frame timing steps an edge one frame at a time and saves it', async ({ page }) => {
  // The pictures are not decoded here (the CI image has no ffmpeg): a placeholder file makes the title
  // a video title, and the probe answer is mocked.
  python(`
import os
p = os.path.join(db.drama_dir(3), 'e2e.mp4')
open(p, 'wb').write(b'not a real video')
db.update_drama(3, source_video_filename='e2e.mp4')
`)
  await page.route('**/api/metadata/dramas/3/analyze-media', (route) =>
    route.fulfill({ json: { drama_id: 3, duration_seconds: 12, has_video: true, has_audio: true, audio_track_count: 1, sample_rate: 8000, fps: 24 } }),
  )
  await page.route('**/api/media/dramas/3/shot-changes*', (route) => {
    const u = new URL(route.request().url())
    return route.fulfill({ json: { start: Number(u.searchParams.get('start')), end: Number(u.searchParams.get('end')), cuts: [4.4] } })
  })
  const { ids } = await open(page)
  await page.getByTestId(`line-${ids[1]}`).click()
  await (await waveformTool(page, 'Find shot changes')).click()
  await expect(page.getByTestId('wave-cut')).toHaveCount(1)
  await page.getByTestId('wave-frame-timing').click()
  const sheet = page.getByRole('dialog', { name: 'Frame timing' })
  await expect(sheet.getByTestId('frame-clock-end')).toContainText('Out 0:04.000 · frame 96')
  await sheet.getByRole('group', { name: 'Out' }).getByRole('button', { name: 'frame ▶' }).click()
  await expect(sheet.getByTestId('frame-clock-end')).toContainText('frame 97')
  await expect.poll(async () => (await lineTimes(page))[1][1]).toBeCloseTo(97 / 24, 2)
  await sheet.getByRole('group', { name: 'In' }).getByRole('button', { name: '◀ frame' }).focus()
  await page.keyboard.press('Shift+ArrowRight')
  await expect(sheet.getByTestId('frame-clock-start')).toContainText('frame 82')

  // The list's single keys are off under the dialog: J would move to another line and Z retime this one.
  await expect.poll(async () => (await lineTimes(page))[1][0]).toBeCloseTo(82 / 24, 2)
  const before = await lineTimes(page)
  const writes: string[] = []
  page.on('request', (r) => { if (r.method() !== 'GET' && r.url().includes('/api/lines/')) writes.push(r.url()) })
  await page.keyboard.press('z')
  await page.keyboard.press('j')
  await page.keyboard.press('e')
  await expect(page.getByTestId(`line-${ids[1]}`)).toHaveAttribute('aria-current', 'true')
  await expect(page.getByTestId(`line-${ids[1]}`).locator('textarea')).toHaveCount(0)
  // "." on the dialog's Close button must not move the playhead behind it either.
  const close = sheet.getByRole('button', { name: 'Close' })
  const clock = await page.getByTestId('player-time').innerText()
  await close.focus()
  await page.keyboard.press('.')
  // Nothing to wait for when the keys are off, so give a wrong save or seek time to show.
  await page.waitForTimeout(500)
  expect(writes).toEqual([])
  await expect(page.getByTestId('player-time')).toHaveText(clock)
  await close.click()
  expect(await lineTimes(page)).toEqual(before)
})

test('beside a video, every waveform button fits inside the card at a laptop width', async ({ page }) => {
  python(`
import os
p = os.path.join(db.drama_dir(3), 'e2e.mp4')
open(p, 'wb').write(b'not a real video')
db.update_drama(3, source_video_filename='e2e.mp4')
`)
  await page.setViewportSize({ width: 1280, height: 800 })
  await open(page)
  const tools = page.getByRole('group', { name: 'Waveform' }).locator('.review-wave-tools')
  await expect(tools.getByRole('button', { name: 'Frame timing' })).toBeVisible()
  const edge = (await tools.boundingBox())!
  for (const b of await tools.getByRole('button').all()) {
    const box = (await b.boundingBox())!
    expect(box.x + box.width, await b.textContent() ?? '').toBeLessThanOrEqual(edge.x + edge.width + 0.5)
  }
  expect(await tools.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true)
})

test('a line’s words show on the waveform, catch a dragged edge, and pick where Split cuts', async ({ page }) => {
  python(`
from core import Line
from segment_splitting import encode_line_words
w = [{'word': '二', 'start': 3.0, 'end': 3.3}, {'word': '三', 'start': 3.3, 'end': 3.6}, {'word': '四', 'start': 3.6, 'end': 3.9}]
db.save_lines(3, [Line(idx=0, start=1.0, end=2.0, zh='一', en='One'),
                  Line(idx=1, start=3.0, end=4.0, zh='二三四', en='Two', word_timings=encode_line_words('二三四', w)),
                  Line(idx=2, start=5.0, end=6.0, zh='五', en='Three')])
`)
  const { ids } = await open(page)
  await page.getByTestId(`line-${ids[0]}`).click()
  await expect(page.getByTestId('wave-split-word')).toBeDisabled()
  await page.getByTestId(`line-${ids[1]}`).click()
  await expect(page.getByTestId('wave-word')).toHaveCount(3)

  // The end, dragged near the last word's end (3.9), lands on it.
  const from = await xOf(page, 4)
  const to = await xOf(page, 3.86)
  await page.mouse.move(from.x, from.y)
  await page.mouse.down()
  await page.mouse.move(to.x, to.y, { steps: 5 })
  await page.mouse.up()
  await expect.poll(async () => (await lineTimes(page))[1][1]).toBe(3.9)

  // The playhead in the second word lights it; Split at word cuts before the nearest word start (3.6).
  const at = await xOf(page, 3.55)
  await page.mouse.click(at.x, at.y)
  await expect(page.locator('.review-wave-word.is-current')).toHaveAttribute('title', /^三:/)
  await (await waveformTool(page, 'Split at word')).click()
  await expect(page.getByLabel('Split at (s)')).toHaveValue('3.6')
  await expect(page.getByLabel('Break after (chars)')).toHaveValue('2')
  await page.getByRole('button', { name: 'Split line' }).click()
  await expect.poll(() => lineTimes(page)).toEqual([[1, 2], [3, 3.6], [3.6, 3.9], [5, 6]])
})

test('Re-align words runs on the ticked lines, and the active line’s new words show when it ends', async ({ page }) => {
  // The aligner's packages, as this PC has them for the test; the server is not asked to check.
  await page.route('**/api/setup/readiness', async (route) => {
    const real = await (await route.fetch()).json()
    await route.fulfill({ json: { ...real, torch: true, torchaudio: true, uroman: true } })
  })
  // The job is mocked: starting it stores the words its save would, and the job list says when it ends.
  let state: 'none' | 'running' | 'done' = 'none'
  let asked: unknown = null
  await page.route('**/api/review-jobs/dramas/3/realign-words', async (route) => {
    asked = route.request().postDataJSON()
    python(`
from segment_splitting import encode_line_words
lines = db.load_line_objects(3, with_words=True)
lines[1].word_timings = encode_line_words('二', [{'word': '二', 'start': 3.2, 'end': 3.7}])
db.save_lines(3, lines, fields=('word_timings',), only_if_unchanged=True, guard_fields=('zh', 'start', 'end'))
`)
    state = 'running'
    await route.fulfill({ json: { job_id: 'realignwords_3', drama_id: 3, line_count: 2 } })
  })
  await page.route((u) => u.pathname === '/api/jobs', (route) =>
    route.fulfill({
      json: state === 'none' ? { items: [], count: 0 } : {
        count: 1,
        items: [{ job_id: 'realignwords_3', drama_id: 3, status: state, progress: state === 'done' ? 1 : 0.5, message: '', error: null,
          description: null, gpu_touching: true, started_at: 1, finished_at: state === 'done' ? 2 : null, updated_at: 2 }],
      },
    }),
  )
  const { ids } = await open(page)
  await page.getByTestId(`line-${ids[1]}`).click()
  await expect(page.getByTestId('wave-word')).toHaveCount(0)

  await page.getByRole('checkbox', { name: 'Select line #2', exact: true }).check()
  await page.getByRole('checkbox', { name: 'Select line #3', exact: true }).check()
  await page.getByTestId('selection-bar').getByRole('button', { name: 'Re-align words' }).click()
  await expect(page.getByText('Re-aligning the words of 2 lines. Jobs shows the progress.')).toBeVisible()
  expect(asked).toEqual({ line_ids: [ids[1], ids[2]] })
  // Nothing refetched the words yet: they are fetched again when the job ends.
  await expect(page.getByTestId('wave-word')).toHaveCount(0)

  state = 'done'
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(page.getByTestId('wave-word')).toHaveCount(1)
  await expect(page.getByTestId('wave-word')).toHaveAttribute('title', /^二:/)
})
