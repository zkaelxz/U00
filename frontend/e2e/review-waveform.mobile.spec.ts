import { execFileSync } from 'node:child_process'
import path from 'node:path'

import { expect, test, type Locator, type Page } from '@playwright/test'
import { e2eLibraryDir } from './e2eLibrary'

// Phones: the waveform starts folded away and opens from a button without
// widening the page.

const repoRoot = path.resolve(process.cwd(), '..')
const libraryDir = e2eLibraryDir(repoRoot)

test.beforeEach(() => {
  const code = `import db, os, wave
from core import Line
db.configure_library_dir(${JSON.stringify(libraryDir)})
p = os.path.join(db.drama_dir(3), 'e2e.wav')
with wave.open(p, 'wb') as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b'\\0\\0' * 8000 * 6)
db.update_drama(3, audio_filename='e2e.wav', source_video_filename=None)
db.save_lines(3, [Line(idx=0, start=3.0, end=4.0, zh='一', en='One')])
`
  execFileSync(process.env.PYTHON ?? 'python', ['-c', code], { cwd: repoRoot })
})

test('folded by default, opens on demand, no sideways scroll', async ({ page }) => {
  await page.route('**/api/media/dramas/3/peaks*', (route) => {
    const n = Number(new URL(route.request().url()).searchParams.get('buckets'))
    return route.fulfill({ json: { start: 0, end: 20, buckets: n, peaks: Array(n).fill(100) } })
  })
  await page.goto('/#/drama/3/review')
  await expect(page.getByRole('button', { name: 'Show waveform' })).toBeVisible()
  await expect(page.getByRole('group', { name: 'Waveform' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Show waveform' }).click()
  await expect(page.getByRole('group', { name: 'Waveform' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
})

// Whether the thumb-sized box around each control's centre still answers as that control, so a neighbour's reach
// past its own box cannot cut it.
async function uncut(locator: Locator) {
  return locator.evaluateAll((els) =>
    els.map((el) => {
      el.scrollIntoView({ block: 'center' })
      const r = el.getBoundingClientRect()
      const cx = r.left + r.width / 2
      const cy = r.top + r.height / 2
      const mine = (x: number, y: number) => el.contains(document.elementFromPoint(x, y))
      return { name: el.getAttribute('aria-label') ?? el.textContent, tall: mine(cx, cy - 21) && mine(cx, cy + 21), wide: mine(cx - 21, cy) && mine(cx + 21, cy) }
    }),
  )
}

const peaks = (page: Page) => page.route('**/api/media/dramas/3/peaks*', (route) => {
  const n = Number(new URL(route.request().url()).searchParams.get('buckets'))
  return route.fulfill({ json: { start: 0, end: 20, buckets: n, peaks: Array(n).fill(100) } })
})

test('the waveform buttons and edge handles are 44px targets that their neighbours do not cut', async ({ page }) => {
  await peaks(page)
  await page.goto('/#/drama/3/review')
  await page.getByRole('button', { name: 'Show waveform' }).click()
  const wave = page.getByRole('group', { name: 'Waveform' })
  const tools = wave.locator('.review-wave-tools')
  await expect(tools.getByRole('button', { name: 'Zoom in' })).toBeVisible()
  const hits = await uncut(tools.getByRole('button'))
  expect(hits.length).toBeGreaterThanOrEqual(4)
  expect(hits.filter((h) => !h.tall || !h.wide)).toEqual([])
  // The fold button sits right above the tools row, whose buttons reached into it.
  expect(await uncut(page.getByRole('button', { name: 'Hide waveform' }))).toEqual([{ name: 'Hide waveform', tall: true, wide: true }])
  await expect(wave.getByRole('slider', { name: 'Line #1 start' })).toBeVisible()
  // A one-second line: each handle reaches outward from its edge, so the two do not cover each other.
  expect((await uncut(wave.getByRole('slider'))).filter((h) => !h.tall || !h.wide)).toEqual([])
})

test('dragging an edge from the outer part of its handle moves it by the drag, not to the finger', async ({ page }) => {
  await peaks(page)
  await page.goto('/#/drama/3/review')
  await page.getByRole('button', { name: 'Show waveform' }).click()
  const end = page.getByRole('slider', { name: 'Line #1 end' })
  await expect(end).toHaveAttribute('aria-valuenow', '4')
  const waveBox = page.getByTestId('wave-box')
  await waveBox.evaluate((el) => el.scrollIntoView({ block: 'center' }))
  const [from, to] = (await page.getByTestId('wave-range').innerText()).split('–').map((t) => {
    const [m, sec] = t.trim().split(':')
    return Number(m) * 60 + Number(sec)
  })
  const pxPerSecond = (await waveBox.boundingBox())!.width / (to - from)
  const grab = (await end.boundingBox())!
  // The handle's centre is well right of the edge at 4.0 s; half a second left of it should land at 3.5 s.
  const x = grab.x + grab.width / 2
  const y = grab.y + grab.height / 2
  await page.mouse.move(x, y)
  await page.mouse.down()
  await page.mouse.move(x - 0.5 * pxPerSecond, y, { steps: 5 })
  await page.mouse.up()
  await expect.poll(async () => {
    const body = await (await page.request.get('/api/review/dramas/3/lines?page=1&page_size=50&only=all')).json()
    return body.lines[0].end
  }).toBeCloseTo(3.5, 1)
})
