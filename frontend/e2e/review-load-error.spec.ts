import { execFileSync } from 'node:child_process'
import path from 'node:path'

import { expect, test, type Page } from '@playwright/test'
import { e2eLibraryDir } from './e2eLibrary'

// A failed lines load on a title with audio, on a short desktop screen: the retry banner sits above the player
// and waveform, so it shows without scrolling. Its phone twin is review-load-error.mobile.spec.ts.

const repoRoot = path.resolve(process.cwd(), '..')
const libraryDir = e2eLibraryDir(repoRoot)

test.use({ viewport: { width: 1280, height: 800 } })

test.beforeEach(() => {
  execFileSync(process.env.PYTHON ?? 'python', ['-c', `import db, os, wave
from core import Line
db.configure_library_dir(${JSON.stringify(libraryDir)})
p = os.path.join(db.drama_dir(3), 'e2e.wav')
with wave.open(p, 'wb') as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b'\\0\\0' * 8000 * 6)
db.update_drama(3, audio_filename='e2e.wav', source_video_filename=None)
db.save_lines(3, [Line(idx=i, start=i + 1, end=i + 2, zh='一', en='Line %d' % i) for i in range(6)])
`], { cwd: repoRoot })
})

async function failLines(page: Page) {
  const state = { fail: true }
  await page.route('**/api/review/dramas/3/lines?*', (route) =>
    state.fail ? route.fulfill({ status: 500, json: { detail: 'Internal Server Error' } }) : route.fallback())
  return state
}

test('a failed lines load shows its retry banner on the first screen, and Retry loads them', async ({ page }) => {
  const lines = await failLines(page)
  await page.goto('/#/drama/3/review')
  const banner = page.getByRole('alert').filter({ has: page.getByRole('button', { name: 'Retry' }) })
  await expect(banner).toBeVisible()
  const dock = page.locator('.review-transport')
  await expect(dock).toBeVisible()
  await expect(banner).toBeInViewport({ ratio: 1 })
  // Above the player strip and waveform, so a taller header can't push it off the screen either.
  const [bannerBox, dockBox] = [(await banner.boundingBox())!, (await dock.boundingBox())!]
  expect(bannerBox.y + bannerBox.height).toBeLessThanOrEqual(dockBox.y)
  expect(await page.evaluate(() => window.scrollY)).toBe(0)
  await expect(banner.getByRole('button', { name: 'Retry' })).not.toBeFocused()

  lines.fail = false
  await banner.getByRole('button', { name: 'Retry' }).click()
  await expect(banner).toBeHidden()
  await expect(page.locator('.review-lines .review-line').filter({ hasText: 'Line 0' })).toBeVisible()
})
