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
