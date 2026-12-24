import { execFileSync } from 'node:child_process'
import path from 'node:path'

import { expect, test } from '@playwright/test'
import { hitHeight, installHitArea } from './hitArea'
import { e2eLibraryDir } from './e2eLibrary'
import { jumpToKind } from './reviewToolbar'

test.beforeEach(async ({ page }) => {
  await installHitArea(page)
})

// Parity R05 on a phone: "Show on its page" is a full touch target and the
// search results fit the screen without sideways scrolling.

const repoRoot = path.resolve(process.cwd(), '..')
const libraryDir = e2eLibraryDir(repoRoot)

test.beforeEach(() => {
  const code = `import db
db.configure_library_dir(${JSON.stringify(libraryDir)})
from core import Line
db.update_drama(3, audio_filename=None, source_video_filename=None)
db.save_lines(3, [Line(idx=i, start=i * 2.0, end=i * 2.0 + 1.5,
                       zh=('独一无二' if i == 44 else f'第{i}句'), en=f'Line {i}') for i in range(50)])
`
  execFileSync(process.env.PYTHON ?? 'python', ['-c', code], { cwd: repoRoot })
})

test('phone: a search hit opens on its page from a 44px button', async ({ page }) => {
  await page.goto('/#/drama/3/review')
  const rows = page.locator('.review-line:not(.review-skeleton)')
  await expect(rows).toHaveCount(40)
  await page.locator('.review-search-toggle').click()
  await page.getByPlaceholder('Search lines').fill('独一无二')
  await expect(rows).toHaveCount(1)

  const show = page.getByRole('button', { name: 'Show on its page: line 45' })
  expect(await hitHeight(show)).toBeGreaterThanOrEqual(44)
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
  expect(overflow).toBeLessThanOrEqual(0)

  await show.tap()
  await expect(rows).toHaveCount(10)
  await expect(page.locator('.review-line[aria-current="true"]')).toContainText('#45')
})

test('phone: the line bar steps to the next flagged line on any page, says when there are no more, and follows Jump to', async ({ page }) => {
  // With audio, so the bar holds Play line too, on the narrowest common phone.
  execFileSync(process.env.PYTHON ?? 'python', ['-c', `import db, os, wave
db.configure_library_dir(${JSON.stringify(libraryDir)})
from core import Line
with wave.open(os.path.join(db.drama_dir(3), 'e2e.wav'), 'wb') as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b'\\0\\0' * 8000 * 100)
db.update_drama(3, audio_filename='e2e.wav')
db.save_lines(3, [Line(idx=i, start=i * 2.0, end=i * 2.0 + 1.5, zh=f'第{i}句', en=f'Line {i}', flag='uncertain' if i in (3, 54) else '') for i in range(60)])
`], { cwd: repoRoot })
  await page.setViewportSize({ width: 360, height: 800 })
  await page.goto('/#/drama/3/review')
  const bar = page.getByRole('toolbar', { name: 'Line actions' })
  const names = () => bar.getByRole('button').evaluateAll((bs) => bs.map((b) => b.getAttribute('aria-label')))
  const active = page.locator('.review-line[aria-current="true"] .review-idx')
  const fits = async () => {
    for (const b of await bar.getByRole('button').all()) {
      const box = (await b.boundingBox())!
      expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(44)
      expect(await b.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true)
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  }
  const next = bar.getByRole('button', { name: 'Next flagged line' })
  await expect(next).toHaveText('Next flagged ›')
  await expect(active).toHaveText('#4')
  expect(await names()).toEqual(['Play line 4', 'Prev line', 'Next line', 'Next flagged line', 'Edit line 4'])
  await fits()

  await next.tap()
  await expect(active).toHaveText('#55')
  // Far enough down its page that a message above the list would be off the screen.
  await next.tap()
  const said = page.getByRole('status').filter({ hasText: 'No more flagged lines.' })
  await expect(said).toBeInViewport({ ratio: 1 })
  const [message, button] = [(await said.boundingBox())!, (await next.boundingBox())!]
  expect(message.y + message.height).toBeLessThanOrEqual(button.y)
  await expect(active).toHaveText('#55')

  await jumpToKind(page, /^Not checked/)
  await page.keyboard.press('Escape')
  await expect(bar.getByRole('button', { name: 'Next unchecked line' })).toHaveText('Next unchecked ›')
  await fits()
  await bar.getByRole('button', { name: 'Next unchecked line' }).tap()
  await expect(active).toHaveText('#56')

  // Search results have the step too; editing puts its own buttons in the bar.
  await page.locator('.review-search-toggle').click()
  await page.getByPlaceholder('Search lines').fill('Line 1')
  await expect(page.locator('.review-line:not(.review-skeleton)')).toHaveCount(11)
  await expect(bar.getByRole('button', { name: 'Next unchecked line' })).toBeVisible()
  await bar.getByRole('button', { name: /^Edit line/ }).tap()
  await expect(bar.getByRole('button')).toHaveText(['Cancel', 'Save', 'Save & next'])
})
