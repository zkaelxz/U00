import { expect, test } from './fixtures'

// The PC's Owner state lives in the server's memory, so another window choosing Guest locks this one too.
test('a window left on Owner asks for the PIN again when the PC went back to Guest', async ({ page }) => {
  let guest = false
  await page.addInitScript(() => sessionStorage.setItem('baihe.pcProfilePicked', 'owner'))
  await page.route((u) => u.pathname === '/api/meta', (r) => r.fulfill({ json: {
    app: 'Baihe Studio', api_version: '0.1', environment: 'production', local: true, pc_profile: { pin_set: true, guest } } }))
  await page.goto('/#/library')
  await expect(page.getByTestId('pc-profile-picker')).toHaveCount(0)

  guest = true
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(page.getByTestId('pc-profile-picker')).toBeVisible()
})

test('after a service restart the window asks for the PIN, and Guest sees a Guest note, not first-run steps', async ({ page }) => {
  await page.addInitScript(() => sessionStorage.setItem('baihe.pcProfilePicked', 'owner'))
  await page.route((u) => u.pathname === '/api/meta', (r) => r.fulfill({ json: {
    app: 'Baihe Studio', api_version: '0.1', environment: 'production', local: true, pc_profile: { pin_set: true, guest: true } } }))
  await page.route((u) => u.pathname === '/api/library/stats', (r) => r.fulfill({ json: {
    total_dramas: 0, total_lines: 0, by_status: {}, by_media_type: {},
    usage: { input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, estimated_cost_usd: 0, call_count: 0, unpriced_calls: 0 } } }))
  await page.goto('/#/library')
  await expect(page.getByTestId('pc-profile-picker')).toBeVisible()
  await expect(page.getByTestId('guest-note')).toContainText('Guest profile')
  await expect(page.getByText('Add your first title')).toHaveCount(0)
  await expect(page.getByText('No titles yet')).toHaveCount(0)
  await expect(page.getByRole('link', { name: /^\+? ?Add$/ })).toHaveCount(0)
})
