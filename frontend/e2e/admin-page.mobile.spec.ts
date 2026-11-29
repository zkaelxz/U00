import { expect, test } from '@playwright/test'

// People and access on a phone (390x844, touch): every pane fits without sideways scroll in light and dark, the
// panes are one row of tabs (one tap to switch), and the person rows are 44px targets.

const ME = {
  auth_enabled: true, signed_in: true, sign_in_configured: true, zone: 'internet',
  permissions: ['library.read', 'admin.diagnostics', 'admin.users.read', 'admin.users'],
  user: { id: 1, email: 'owner@example.com', display_name: 'Owner', is_admin: true, is_local_owner: false },
}
const USER = (id: number, email: string, extra: Record<string, unknown> = {}) => ({
  id, email, display_name: '', is_admin: false, is_active: true, has_google_binding: true,
  created_at: '2026-09-29T10:00:00Z', permissions: ['library.read'], active_sessions: 1, is_self: false, ...extra,
})

for (const scheme of ['light', 'dark'] as const) {
  test(`phone ${scheme}: People and access fits and its rows are tappable`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: scheme })
    await page.route('**/api/meta', (r) => r.fulfill({ json: { app: 'Baihe Studio', api_version: '0.1', environment: 'production', local: true } }))
    await page.route('**/api/auth/me', (r) => r.fulfill({ json: ME }))
    await page.route('**/api/jobs', (r) => r.fulfill({ json: { items: [], count: 0 } }))
    await page.route('**/api/admin/users', (r) => r.fulfill({ json: { users: [
      USER(1, 'owner@example.com', { is_admin: true, is_self: true }),
      USER(2, `a-very-long-address-${'x'.repeat(80)}@example.com`),
    ] } }))
    await page.route('**/api/admin/audit**', (r) => r.fulfill({ json: { events: [
      { id: 1, ts: '2026-09-30T12:01:00Z', user_id: 2, action: 'login.success', detail: `user 2 ip 203.0.113 ${'y'.repeat(120)}` },
    ], next_before_id: null, actions: ['login.success'] } }))
    await page.route('**/api/diagnostics/remote-health/ip-check', (r) => r.fulfill({ json: { configured: true } }))
    await page.route('**/api/diagnostics/remote-setup', (r) => r.fulfill({ json: {
      steps: [{ id: 'name', title: 'Choose the public name', state: 'todo', message: 'Pick a name such as baihe.your-domain, point its DNS record at your home, then enter it below.', who: 'you' }],
      next: 'name', fields: { public_url: false, google_client_id: false, google_client_secret: false }, restart_needed: false } }))
    await page.goto('/#/admin')
    await expect(page.getByRole('heading', { name: 'People and access', level: 1 })).toBeVisible()
    const rows = page.getByRole('list', { name: 'People' }).locator(':scope > li > details > summary')
    await expect(rows).toHaveCount(2)
    for (let n = 0; n < 2; n++) {
      await rows.nth(n).tap()
      const box = await rows.nth(n).boundingBox()
      expect(box!.height).toBeGreaterThanOrEqual(44)
    }
    const noSideScroll = async () => {
      const { scroll, client } = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth }))
      expect(scroll, 'page scrolls sideways').toBeLessThanOrEqual(client)
    }
    await noSideScroll()
    await page.getByRole('tab', { name: 'Activity log' }).tap()
    await expect(page.getByRole('table', { name: 'Activity log' })).toBeVisible()
    await noSideScroll()
    await page.getByRole('tab', { name: 'Remote access' }).tap()
    await expect(page.getByRole('heading', { name: 'Set up remote access' })).toBeVisible()
    await noSideScroll()
    if (process.env.JOBS_SCREENS_DIR) await page.screenshot({ path: `${process.env.JOBS_SCREENS_DIR}/admin-phone-${scheme}.png`, fullPage: true })
  })
}

for (const count of [2, 6]) {
  test(`phone: the Rights table fits with ${count} members and each switch names its member`, async ({ page }) => {
    const rights = ['library.read', 'lines.read', 'lines.edit', 'jobs.start', 'jobs.cancel', 'review.use']
    const names = ['Alex Example', 'Sam Example', 'Robin Example', 'Casey Example', 'Jordan Example', 'Morgan Example']
    await page.route('**/api/meta', (r) => r.fulfill({ json: { app: 'Baihe Studio', api_version: '0.1', environment: 'production', local: true } }))
    await page.route('**/api/auth/me', (r) => r.fulfill({ json: ME }))
    await page.route('**/api/jobs', (r) => r.fulfill({ json: { items: [], count: 0 } }))
    await page.route('**/api/admin/users', (r) => r.fulfill({ json: { member_permissions: rights, users: [
      USER(1, 'owner@example.com', { is_admin: true, is_self: true }),
      ...names.slice(0, count).map((n, i) => USER(10 + i, `member-${i}@example.com`, { display_name: n, permissions: ['library.read'] })),
    ] } }))
    await page.goto('/#/admin')
    const grid = page.getByTestId('admin-rights')
    await expect(grid).toBeVisible()
    const client = await page.evaluate(() => document.documentElement.clientWidth)
    const table = await grid.locator('table').boundingBox()
    expect(table!.width, 'table is wider than the screen').toBeLessThanOrEqual(client)
    const firstRow = grid.locator('tbody tr').first()
    await expect(firstRow.locator('td')).toHaveCount(count)
    for (const td of await firstRow.locator('td').all()) {
      const box = await td.boundingBox()
      expect(box!.x, 'a member line is clipped on the left').toBeGreaterThanOrEqual(0)
      expect(box!.x + box!.width, 'a member line is clipped on the right').toBeLessThanOrEqual(client)
    }
    await expect(page.getByRole('switch', { name: 'See the library for Alex Example' }).first()).toBeVisible()
    await expect(firstRow.locator('td').first()).toHaveCSS('min-height', '44px')
    const { scroll } = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth }))
    expect(scroll, 'page scrolls sideways').toBeLessThanOrEqual(client)
    if (process.env.JOBS_SCREENS_DIR) await grid.screenshot({ path: `${process.env.JOBS_SCREENS_DIR}/rights-phone-${count}.png` })
  })
}
