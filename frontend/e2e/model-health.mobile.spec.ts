import { expect, test } from '@playwright/test'

import { guardWrites, status } from './modelHealthMocks'
import { hitHeight, installHitArea } from './hitArea'
import { enableDeveloperMode } from './sourceHelpers'

test.beforeEach(async ({ page }) => {
  await installHitArea(page)
})

// Cloud models card on a phone (390x844, touch): no sideways scroll, 44px
// targets for its buttons and links, and the two-step preset switch.
// Every /api/models call that isn't a GET is mocked (catch-all guard).
// Set MODEL_HEALTH_SHOTS_DIR=<dir> to save phone screenshots.

const SHOTS = process.env.MODEL_HEALTH_SHOTS_DIR

test('phone: the card fits, targets are 44px, and a switch asks twice', async ({ page }) => {
  const unmocked = await guardWrites(page)
  // The Compare in Benchmark Lab links show only with Developer Mode on, and they are targets to measure too.
  await enableDeveloperMode(page)
  await page.route('**/api/models/status', (r) => r.fulfill({ json: status() }))
  let posted = 0
  await page.route('**/api/models/presets/*/switch', (r) => {
    posted += 1
    return r.fulfill({ json: { preset_id: 9, engine: 'deepseek', from_model: 'deepseek-chat', to_model: 'deepseek-v4-flash' } })
  })
  await page.goto('/#/diagnostics?card=model-status')
  const card = page.getByRole('region', { name: 'Cloud models' })
  await expect(page.locator(':is(.section-flat-head, summary):has(> .section-title:text-is("Cloud models")) .section-summary')).toContainText('2 warnings')
  await card.scrollIntoViewIfNeeded()

  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
  expect(overflow).toBeLessThanOrEqual(0)

  const targets = card.locator('ul.model-list').first().locator('button, a').or(card.locator('.model-health-lead button'))
  const n = await targets.count()
  expect(n).toBeGreaterThanOrEqual(4)
  for (let i = 0; i < n; i++) {
    const box = await targets.nth(i).boundingBox()
    expect(box, `target ${i}`).not.toBeNull()
    expect(await hitHeight(targets.nth(i)), `target ${i} height`).toBeGreaterThanOrEqual(44)
    expect(box!.x + box!.width).toBeLessThanOrEqual(390)
  }
  const fold = card.locator('summary', { hasText: 'Other configured models' })
  expect((await hitHeight(fold))).toBeGreaterThanOrEqual(44)

  if (SHOTS) {
    await card.screenshot({ path: `${SHOTS}/model-health-phone-card.png` })
    await page.screenshot({ path: `${SHOTS}/model-health-phone-390x844.png` })
  }

  const row = card.locator('li', { hasText: 'Preset: Old DeepSeek' })
  await row.getByRole('button', { name: 'Switch Preset: Old DeepSeek to deepseek-v4-flash' }).tap()
  expect(posted).toBe(0)
  const confirm = row.getByRole('button', { name: 'Confirm switch to deepseek-v4-flash' })
  expect((await hitHeight(confirm))).toBeGreaterThanOrEqual(44)
  if (SHOTS) await card.screenshot({ path: `${SHOTS}/model-health-phone-confirm.png` })
  await confirm.tap()
  await expect(card.getByTestId('model-health-notice')).toHaveText('Preset: Old DeepSeek now uses deepseek-v4-flash.')
  expect(posted).toBe(1)
  expect(unmocked).toEqual([])
})
