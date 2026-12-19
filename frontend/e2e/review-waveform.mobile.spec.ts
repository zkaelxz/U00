import { execFileSync } from 'node:child_process'
import path from 'node:path'

import { expect, test } from '@playwright/test'
import { e2eLibraryDir } from './e2eLibrary'
import { openReviewMore, openWaveform } from './reviewToolbar'

// Phones: the waveform starts folded away and opens from the More sheet without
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
db.save_lines(3, [Line(idx=0, start=1.0, end=2.0, zh='一', en='One')])
`
  execFileSync(process.env.PYTHON ?? 'python', ['-c', code], { cwd: repoRoot })
})

test('folded by default, opens on demand, no sideways scroll', async ({ page }) => {
  await page.route('**/api/media/dramas/3/peaks*', (route) => {
    const n = Number(new URL(route.request().url()).searchParams.get('buckets'))
    return route.fulfill({ json: { start: 0, end: 20, buckets: n, peaks: Array(n).fill(100) } })
  })
  await page.goto('/#/drama/3/review')
  await expect(page.locator('.review-line:not(.review-skeleton)')).toHaveCount(1)
  await expect(page.getByRole('group', { name: 'Waveform' })).toHaveCount(0)
  const toggle = (await openReviewMore(page)).getByRole('button', { name: 'Waveform' })
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await toggle.click()
  await expect(page.getByRole('dialog', { name: 'More' })).toBeHidden()
  await expect(page.getByRole('group', { name: 'Waveform' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
})

test('the waveform buttons are 44px targets that their neighbours do not cut', async ({ page }) => {
  await page.route('**/api/media/dramas/3/peaks*', (route) => {
    const n = Number(new URL(route.request().url()).searchParams.get('buckets'))
    return route.fulfill({ json: { start: 0, end: 20, buckets: n, peaks: Array(n).fill(100) } })
  })
  await page.goto('/#/drama/3/review')
  await openWaveform(page)
  const tools = page.getByRole('group', { name: 'Waveform' }).locator('.review-wave-tools')
  await expect(tools.getByRole('button', { name: 'Zoom in' })).toBeVisible()
  const hits = await tools.getByRole('button').evaluateAll((els) =>
    els.map((el) => {
      el.scrollIntoView({ block: 'center' })
      const r = el.getBoundingClientRect()
      const cx = r.left + r.width / 2
      const cy = r.top + r.height / 2
      const mine = (x: number, y: number) => el.contains(document.elementFromPoint(x, y))
      return { name: el.getAttribute('aria-label') ?? el.textContent, tall: mine(cx, cy - 21) && mine(cx, cy + 21), wide: mine(cx - 21, cy) && mine(cx + 21, cy) }
    }),
  )
  expect(hits.length).toBeGreaterThanOrEqual(4)
  expect(hits.filter((h) => !h.tall || !h.wide)).toEqual([])
})
