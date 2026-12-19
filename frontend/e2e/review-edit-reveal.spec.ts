import { execFileSync } from 'node:child_process'
import path from 'node:path'

import { expect, test, type Page } from '@playwright/test'
import { e2eLibraryDir } from './e2eLibrary'

// The real seeded API (drama 3, 120 lines with audio), All tools view: after Save & next the next line's editor,
// its buttons included, sits whole between the sticky chrome and the window's foot, with the caret in its
// Translation box; with reduced motion it gets there without a scroll animation.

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

// Every scroll position the page or the lines' own scroller passes through, so an animation shows as many steps.
async function recordScrolls(page: Page) {
  await page.evaluate(() => {
    const seen: number[] = []
    ;(window as unknown as { scrollSteps: number[] }).scrollSteps = seen
    document.addEventListener('scroll', (e) => {
      const t = e.target
      seen.push(t instanceof HTMLElement ? t.scrollTop : window.scrollY)
    }, true)
  })
}

async function saveAndNextFromLine11(page: Page) {
  await page.goto('/#/drama/3/review')
  await page.getByTestId('line-en').first().click()
  await page.getByLabel('Translation').press('Escape')
  for (let i = 0; i < 10; i++) await page.keyboard.press('j')
  await page.keyboard.press('Enter')
  const box = page.getByLabel('Translation')
  await expect(box).toHaveValue('Line 10')
  await box.fill('Edited line 10')
  await recordScrolls(page)
  await box.press('Enter')
  await expect(page.getByLabel('Translation')).toHaveValue('Line 11')
  await expect(page.getByLabel('Translation')).toBeFocused()
}

// The new editor's top and its buttons' foot, against the sticky toolbar's foot and the window's.
async function editorFits(page: Page) {
  return page.evaluate(() => {
    const row = document.querySelector('.review-line.is-active')!.getBoundingClientRect()
    const box = document.querySelector('textarea[aria-label="Translation"], [aria-label="Translation"]')!.getBoundingClientRect()
    const buttons = [...document.querySelectorAll<HTMLElement>('.review-line.is-active button')]
      .filter((b) => ['Save & next', 'Save', 'Cancel'].includes(b.textContent?.trim() ?? ''))
    const bar = document.querySelector('.review-toolbar')!.getBoundingClientRect()
    const chrome = Math.max(0, bar.bottom)
    const foot = Math.max(...buttons.map((b) => b.getBoundingClientRect().bottom))
    return { buttons: buttons.length, below: Math.min(row.top, box.top) >= chrome - 1, inside: foot <= window.innerHeight }
  })
}

for (const size of [{ width: 1280, height: 800 }, { width: 1920, height: 1080 }]) {
  test(`${size.width}x${size.height}: Save & next brings the whole next editor into view`, async ({ page }) => {
    await page.setViewportSize(size)
    await saveAndNextFromLine11(page)
    await expect.poll(() => editorFits(page)).toEqual({ buttons: 3, below: true, inside: true })
  })

  // #40 ends the first page of 40, so the next editor opens once page 2 has loaded.
  test(`${size.width}x${size.height}: Save & next from a page's last line opens the next page's first line in view`, async ({ page }) => {
    await page.setViewportSize(size)
    await page.goto('/#/drama/3/review')
    await page.getByTestId('line-en').nth(39).click()
    const box = page.getByLabel('Translation')
    await expect(box).toHaveValue('Line 39')
    await box.fill('Edited line 39')
    await box.press('Enter')
    await expect(page.getByLabel('Translation')).toHaveValue('Line 40')
    await expect(page.getByLabel('Translation')).toBeFocused()
    await expect.poll(() => editorFits(page)).toEqual({ buttons: 3, below: true, inside: true })
  })
}

test('reduced motion: the next editor is brought into view without a scroll animation', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 1280, height: 800 })
  await saveAndNextFromLine11(page)
  await expect.poll(() => editorFits(page)).toEqual({ buttons: 3, below: true, inside: true })
  await page.waitForTimeout(400)
  const steps = await page.evaluate(() => new Set((window as unknown as { scrollSteps: number[] }).scrollSteps).size)
  // Focusing the Translation box may scroll once, the reveal once more; an animation passes through many places.
  expect(steps).toBeLessThanOrEqual(2)
})
