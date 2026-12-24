import { expect, test } from './fixtures'
import { openSettingsGroups } from './settingsNav'

test('two quick toggle saves keep both, even when the first answer arrives last', async ({ page }) => {
  await page.goto('/#/settings')
  await openSettingsGroups(page, 'Transcription and jobs')
  const a = page.getByRole('switch', { name: 'Use the GPU' })
  const b = page.getByRole('switch', { name: 'Resume translation batches on start' })
  const aBefore = await a.isChecked()
  const bBefore = await b.isChecked()

  // The first save is answered only after the second one, with the overview as it was before the second.
  let releaseFirst!: () => void
  const firstHeld = new Promise<void>((resolve) => (releaseFirst = resolve))
  let posts = 0
  await page.route('**/api/settings', async (route) => {
    if (route.request().method() !== 'POST') return route.fallback()
    const mine = ++posts
    const response = await route.fetch()
    if (mine === 1) await firstHeld
    await route.fulfill({ response })
  })

  await a.click()
  const secondSaved = page.waitForResponse((r) => r.url().endsWith('/api/settings') && r.request().method() === 'POST' && posts === 2)
  await b.click()
  await secondSaved
  releaseFirst()
  await expect(a).toBeChecked({ checked: !aBefore })
  await expect(b).toBeChecked({ checked: !bBefore })

  await page.unroute('**/api/settings')
  for (const [box, before] of [[a, aBefore], [b, bBefore]] as const) {
    const restored = page.waitForResponse((r) => r.url().endsWith('/api/settings') && r.request().method() === 'POST')
    await box.click()
    await restored
    await expect(box).toBeChecked({ checked: before })
  }
})

test('coming back to the tab never undoes a switch flipped while the values reload', async ({ page }) => {
  await page.goto('/#/settings')
  await openSettingsGroups(page, 'Transcription and jobs')
  const gpu = page.getByRole('switch', { name: 'Use the GPU' })
  const before = await gpu.isChecked()

  // The reload reads the values before the switch is saved and is answered after it.
  let release!: () => void
  const held = new Promise<void>((resolve) => (release = resolve))
  let read!: () => void
  const hasRead = new Promise<void>((resolve) => (read = resolve))
  await page.route('**/api/settings', async (route) => {
    if (route.request().method() !== 'GET') return route.fallback()
    const response = await route.fetch()
    read()
    await held
    await route.fulfill({ response })
  })
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await hasRead

  const saved = () => page.waitForResponse((r) => r.url().endsWith('/api/settings') && r.request().method() === 'POST')
  await Promise.all([saved(), gpu.click()])
  const reloaded = page.waitForResponse((r) => r.url().endsWith('/api/settings') && r.request().method() === 'GET')
  release()
  await (await reloaded).finished()
  await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 200)))
  await expect(gpu).toBeChecked({ checked: !before })

  await page.unroute('**/api/settings')
  await Promise.all([saved(), gpu.click()]) // restore
  await expect(gpu).toBeChecked({ checked: before })
})
