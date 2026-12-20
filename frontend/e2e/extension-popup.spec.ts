import { fileURLToPath } from 'node:url'

import { expect, test, type Page } from '@playwright/test'

// The extension's toolbar popup: Chrome stops a popup at 600 px tall and scrolls anything taller, so no tab or view may pass it.
// popup.html is opened straight from the extension folder with a stubbed chrome API.
const POPUP = fileURLToPath(new URL('../../extension/popup.html', import.meta.url))
const CHROME_POPUP_MAX_HEIGHT = 600

test.use({ viewport: { width: 340, height: CHROME_POPUP_MAX_HEIGHT } })

// "online" answers the health check with no engine chosen, which gives the longest status message; "offline" leaves the error notice showing.
async function openPopup(page: Page, online: boolean) {
  await page.addInitScript((up) => {
    const noop = () => {}
    ;(window as unknown as { chrome: unknown }).chrome = {
      runtime: { onMessage: { addListener: noop }, sendMessage: async () => (up ? { ok: true, data: {} } : { ok: false }), getManifest: () => ({ version: '0.0.0' }), openOptionsPage: noop },
      storage: { local: { get: async () => ({}), set: async () => {} }, session: { get: async () => ({}), set: async () => {}, remove: async () => {} } },
      tabs: { query: async () => [], sendMessage: async () => ({}), create: noop },
      permissions: { request: async () => true },
      scripting: { executeScript: async () => [] },
    }
  }, online)
  await page.goto(`file://${POPUP}`)
  await expect(page.locator('#status')).not.toHaveText('Checking the app…')
}

// The popup's height is its visible view plus the body padding.
const shown = (page: Page) =>
  page.evaluate(() => (document.querySelector('main:not([hidden])') as HTMLElement).getBoundingClientRect().height + 20)

for (const online of [true, false]) {
  for (const mode of ['Quick translate', 'Save to a title']) {
    test(`${online ? 'online' : 'offline'}, ${mode}: no tab is taller than the popup`, async ({ page }) => {
      await openPopup(page, online)
      await page.getByRole('button', { name: mode }).click()
      for (const tab of ['Page', 'Chapter', 'Text', 'Video', 'Auto']) {
        await page.getByRole('tab', { name: tab }).click()
        expect(await shown(page), `${mode} / ${tab}`).toBeLessThanOrEqual(CHROME_POPUP_MAX_HEIGHT)
      }
    })
  }
}

test('the lettering controls open on their own view that fits, and Back returns', async ({ page }) => {
  await openPopup(page, true)
  await page.getByRole('button', { name: /^Lettering/ }).click()
  await expect(page.getByLabel('Font', { exact: true })).toBeVisible()
  await expect(page.getByLabel(/Balloon fill/)).toBeVisible()
  expect(await shown(page)).toBeLessThanOrEqual(CHROME_POPUP_MAX_HEIGHT)
  await page.getByRole('button', { name: 'Back' }).click()
  await expect(page.getByRole('tab', { name: 'Page' })).toBeVisible()
})

test('a status message cut to two lines keeps its full text behind an (i)', async ({ page }) => {
  await openPopup(page, true)
  await page.getByRole('button', { name: 'Help: read the whole message' }).focus()
  await expect(page.locator('#help-status')).toContainText('Ollama is the one engine that needs no key')
})
