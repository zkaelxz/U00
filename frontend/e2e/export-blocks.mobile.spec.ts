import { expect, test } from '@playwright/test'

import { asMediaType, exportBlock, mockExportReady, openExportBlock } from './exportBlocks'
import { BLOCKS, FIRST_OPEN, SEEDED_OPEN, expectOpen, mockSoftsubRun, summaryOf } from './exportBlocksCases'
import { hitHeight, installHitArea } from './hitArea'

test.beforeEach(async ({ page }) => {
  await installHitArea(page)
  await mockExportReady(page)
})

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

const noSideScroll = (page: import('@playwright/test').Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)

test('headings are 44px tall, each kind opens its own block and nothing scrolls sideways', async ({ page }) => {
  await page.goto('/#/drama/3/export')
  await expectOpen(page, { [FIRST_OPEN.video]: true, 'Burned-in video': false, 'Subtitle file': false })
  // A video title has no Audiobook or EPUB block.
  for (const title of BLOCKS.filter((b) => b !== 'Audiobook' && b !== 'EPUB')) expect(await hitHeight(summaryOf(page, title))).toBeGreaterThanOrEqual(44)
  expect(await noSideScroll(page)).toBeLessThanOrEqual(0)

  await page.goto('/#/drama/1/export')
  await expectOpen(page, { [SEEDED_OPEN.audio]: true, [FIRST_OPEN.audio]: false })
  await page.goto('/#/drama/2/export')
  await expectOpen(page, { [SEEDED_OPEN.novel]: true, [FIRST_OPEN.novel]: false })
  await asMediaType(page, 'other')
  await page.goto('/#/drama/1/export')
  await expectOpen(page, { [FIRST_OPEN.subtitle]: true })
  expect(await noSideScroll(page)).toBeLessThanOrEqual(0)
})

test('a tap folds a block, the choice survives a reload, and a running job stays visible', async ({ page }) => {
  const { finish } = await mockSoftsubRun(page, 3)
  await page.goto('/#/drama/3/export')
  await openExportBlock(page, 'Video with a subtitle track')
  const group = exportBlock(page, 'Video with a subtitle track')
  await group.getByRole('button', { name: 'Start subtitle-track video export' }).click()
  await expect(group.getByTestId('job-status')).toContainText('Running')
  await summaryOf(page, 'Burned-in video').tap()
  await expectOpen(page, { 'Burned-in video': true, 'Video with a subtitle track': false })
  await expect(group.getByTestId('job-status')).toContainText('Running')
  finish()
  await expect(page.getByTestId('artifact-softsub').getByRole('link')).toHaveText('Download softsub_video_1.mkv')
  await page.reload()
  await expectOpen(page, { 'Burned-in video': true, 'Video with a subtitle track': false })
})

test('the Export video form and its result fit a phone, every choice 44px tall', async ({ page }) => {
  await page.route('**/api/workflow/dramas/3/progress', async (route) => {
    const resp = await route.fetch()
    await route.fulfill({ response: resp, json: { ...(await resp.json()), has_dub_track: true } })
  })
  await page.route('**/api/artifacts/dramas/3/export_video/info', (route) =>
    route.fulfill({ json: { name: 'export_video_3.mkv', size: 4096, kind: 'export_video' } }),
  )
  await page.goto('/#/drama/3/export')
  const group = exportBlock(page, 'Export video')
  await group.getByLabel('File type', { exact: true }).selectOption('mkv')
  await group.getByLabel('Dub track', { exact: true }).selectOption('add')
  for (const label of ['File type', 'Subtitles', 'Language', 'Subtitle format', 'Dub track', 'Plays first']) {
    expect(await hitHeight(group.getByLabel(label, { exact: true }))).toBeGreaterThanOrEqual(44)
  }
  expect(await hitHeight(group.getByRole('button', { name: 'Start video export' }))).toBeGreaterThanOrEqual(44)
  await expect(group.getByRole('link', { name: 'Download export_video_3.mkv' })).toBeVisible()
  await group.getByLabel('Subtitles', { exact: true }).selectOption('burned')
  await group.getByText('ASS style', { exact: true }).tap()
  await expect(group.getByLabel(/^Font size/)).toBeVisible()
  expect(await noSideScroll(page)).toBeLessThanOrEqual(0)
})

test('unavailable exports are disabled with a one-line reason and fit the width', async ({ page }) => {
  await mockExportReady(page, { hasSourceVideo: false })
  await page.goto('/#/drama/3/export')
  await expect(summaryOf(page, 'Burned-in video')).toContainText('No source video yet. Add one in Transcribe.')
  await openExportBlock(page, 'Video with a subtitle track')
  await expect(exportBlock(page, 'Video with a subtitle track').getByRole('button', { name: 'Start subtitle-track video export' })).toBeDisabled()
  expect(await noSideScroll(page)).toBeLessThanOrEqual(0)
})
