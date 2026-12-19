import { execFileSync } from 'node:child_process'
import path from 'node:path'

import { expect, test } from '@playwright/test'
import { e2eLibraryDir } from './e2eLibrary'

// Phone, 120 lines with audio: after Save & next on the line bar, the next line's editor sits whole between the
// sticky toolbar and the fixed line bar, which carries its Save buttons, with the caret in its Translation box.

const repoRoot = path.resolve(process.cwd(), '..')
const libraryDir = e2eLibraryDir(repoRoot)

test.beforeEach(() => {
  const code = `import db, os, wave
from core import Line
db.configure_library_dir(${JSON.stringify(libraryDir)})
p = os.path.join(db.drama_dir(3), 'e2e.wav')
with wave.open(p, 'wb') as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b'\\0\\0' * 8000 * 125)
db.update_drama(3, audio_filename='e2e.wav', source_video_filename=None)
db.save_lines(3, [Line(idx=i, start=i, end=i + 1, zh='一', en='Line %d' % i) for i in range(120)])
`
  execFileSync(process.env.PYTHON ?? 'python', ['-c', code], { cwd: repoRoot })
})

test('phone: Save & next brings the whole next editor into view above the line bar', async ({ page }) => {
  await page.goto('/#/drama/3/review')
  await page.locator('.review-line').first().click()
  const bar = page.getByRole('toolbar', { name: 'Line actions' })
  for (let i = 0; i < 10; i++) await bar.getByRole('button', { name: 'Next line' }).click()
  await bar.getByRole('button', { name: 'Edit #11' }).click()
  const box = page.getByLabel('Translation')
  await expect(box).toHaveValue('Line 10')
  await box.fill('Edited line 10')
  await bar.getByRole('button', { name: 'Save & next' }).click()
  await expect(page.getByLabel('Translation')).toHaveValue('Line 11')
  await expect(page.getByLabel('Translation')).toBeFocused()

  await expect.poll(() => page.evaluate(() => {
    const row = document.querySelector('.review-line.is-active')!.getBoundingClientRect()
    const chrome = Math.max(0, document.querySelector('.review-toolbar')!.getBoundingClientRect().bottom)
    const lineBar = document.querySelector('.review-editbar')!.getBoundingClientRect()
    return { below: row.top >= chrome - 1, aboveBar: row.bottom <= lineBar.top + 1, barShown: lineBar.bottom <= window.innerHeight + 1 }
  })).toEqual({ below: true, aboveBar: true, barShown: true })
})
