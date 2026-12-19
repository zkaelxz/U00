import { execFileSync } from 'node:child_process'
import path from 'node:path'

import { expect, test } from '@playwright/test'
import { e2eLibraryDir } from './e2eLibrary'
import { openReviewMore } from './reviewToolbar'

// Phone, audio-only title: no blank caption card between cues, one sticky row (filter, search, More)
// that fits, and a single player strip whose other controls are in More's Player section.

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
db.save_lines(3, [Line(idx=i, start=i + 1, end=i + 2, zh='一', en='Line %d' % i) for i in range(6)])
`
  execFileSync(process.env.PYTHON ?? 'python', ['-c', code], { cwd: repoRoot })
})

test('phone: no blank caption card and the sticky row is not clipped', async ({ page }) => {
  await page.goto('/#/drama/3/review')
  await expect(page.getByRole('button', { name: 'Show: All lines 6' })).toBeVisible()
  await expect(page.locator('.review-player-row button.review-play')).toBeVisible()
  await expect(page.getByTestId('player-caption')).toBeHidden()
  const row = page.locator('.review-row-a')
  expect(await row.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
})

test('phone: one player strip on one row; Hide player and Pop out are 44px rows in More', async ({ page }) => {
  await page.goto('/#/drama/3/review')
  await expect(page.locator('.review-player-row')).toHaveCount(1)
  const play = (await page.locator('.review-player-row button.review-play').boundingBox())!
  const seek = (await page.locator('.review-player-row').getByRole('slider', { name: 'Seek' }).boundingBox())!
  expect(Math.abs(seek.y + seek.height / 2 - (play.y + play.height / 2))).toBeLessThan(4)
  const player = (await openReviewMore(page)).getByRole('region', { name: 'Player' })
  for (const name of ['Hide player', 'Pop out']) {
    const box = (await player.getByRole('button', { name }).boundingBox())!
    expect(box.height, name).toBeGreaterThanOrEqual(44)
  }
})

for (const view of ['full', 'simple'] as const) {
  test(`phone, ${view} view: the floating player opens above the line bar, so its buttons stay tappable`, async ({ page }) => {
    // Phones have no always-on-top window, so Pop out floats the player in the page.
    await page.addInitScript((view) => {
      Object.defineProperty(window, 'documentPictureInPicture', { configurable: true, value: undefined })
      localStorage.setItem('baihe.pref.title.view', JSON.stringify(view))
    }, view)
    // A flagged line puts Simple view's check queue on screen, whose bar has taller two-line buttons.
    execFileSync(process.env.PYTHON ?? 'python', ['-c', `import db
from core import Line
db.configure_library_dir(${JSON.stringify(libraryDir)})
db.save_lines(3, [Line(idx=i, start=i + 1, end=i + 2, zh='一', en='Line %d' % i, flag='uncertain' if i == 2 else '') for i in range(6)])
`], { cwd: repoRoot })
    await page.goto('/#/drama/3/review')
    const bar = page.getByRole('toolbar', { name: 'Line actions' })
    await expect(bar).toBeVisible()
    // Simple folds the player away until its Player button brings it back; the button is with the title's controls, in the panel More opens.
    if (view === 'simple') {
      const more = page.locator('.workspace-header').getByRole('button', { name: 'More', exact: true })
      await more.tap()
      await page.locator('.steps-fold-controls').getByRole('button', { name: 'Player', exact: true }).tap()
      await more.tap()
      await page.getByRole('button', { name: 'Pop out' }).tap()
    } else {
      await (await openReviewMore(page)).getByRole('button', { name: 'Pop out' }).tap()
    }
    const float = page.getByRole('group', { name: 'Floating player' })
    await expect(float).toBeVisible()
    await expect
      .poll(async () => {
        const box = (await float.boundingBox())!
        return box.y + box.height - (await bar.boundingBox())!.y
      })
      .toBeLessThanOrEqual(0)
    await bar.getByRole('button').last().tap({ trial: true })
  })
}

test('phone: the floating player opens above the selection bar, not over Actions… and Clear', async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(window, 'documentPictureInPicture', { configurable: true, value: undefined })
    localStorage.setItem('baihe.pref.title.view', JSON.stringify('full'))
  })
  await page.goto('/#/drama/3/review')
  await page.locator('.review-line:not(.review-skeleton)').first().getByRole('checkbox').check({ force: true })
  const selbar = page.getByTestId('selection-bar')
  await expect(selbar).toBeVisible()
  await (await openReviewMore(page)).getByRole('button', { name: 'Pop out' }).tap()
  const float = page.getByRole('group', { name: 'Floating player' })
  await expect(float).toBeVisible()
  await expect
    .poll(async () => {
      const box = (await float.boundingBox())!
      return box.y + box.height - (await selbar.boundingBox())!.y
    })
    .toBeLessThanOrEqual(0)
  await selbar.getByRole('button', { name: 'Clear' }).tap({ trial: true })
})

test('phone: with many lines the filter button keeps its count and the row still fits at 360px', async ({ page }) => {
  execFileSync(process.env.PYTHON ?? 'python', ['-c', `import db
from core import Line
db.configure_library_dir(${JSON.stringify(libraryDir)})
db.save_lines(3, [Line(idx=i, start=i + 1, end=i + 1.5, zh='一', en='Line %d' % i) for i in range(120)])
`], { cwd: repoRoot })
  await page.setViewportSize({ width: 360, height: 780 })
  await page.goto('/#/drama/3/review')
  const filter = page.getByRole('button', { name: 'Show: All lines 120' })
  await expect(filter).toHaveText('All 120 ▾')
  expect(await filter.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true)
  const row = page.locator('.review-row-a')
  expect(await row.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true)
  await expect(row.getByRole('button', { name: 'Next page' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
})
