import { expect, test } from '@playwright/test'

import { TRACKED, mockAccess, openProxy } from './sourcesAccessMocks'
import { mockSources, openManage, posted } from './sourcesMocks'

// Desktop: Check now and the tracked series' auto-import drama (New
// chapters on Updates), sign-in and per-tier tests (a source's Details) and the proxy
// (Manage sources > Network). Every call is mocked (sourcesMocks.ts, sourcesAccessMocks.ts).

test('a failed read of the tracked series says so and retries, not "No tracked series yet"', async ({ page }) => {
  const s = await mockSources(page, { tracked: TRACKED, trackedFail: true })
  await mockAccess(page, s)
  await page.goto('/#/updates')
  const alert = page.getByRole('alert').filter({ hasText: 'Could not load this.' })
  await expect(alert).toBeVisible()
  await expect(page.getByText('No tracked series yet.')).toHaveCount(0)
  s.trackedFail = false
  await alert.getByRole('button', { name: 'Retry' }).click()
  await expect(page.getByRole('heading', { name: 'Checking for new chapters' })).toBeVisible()
  await expect(alert).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})

test('check now runs, reports, and reloads the lists; auto-import title is saved', async ({ page }) => {
  const s = await mockSources(page, { tracked: TRACKED })
  await mockAccess(page, s)
  await page.goto('/#/updates')
  const news = page.getByRole('main')
  await news.getByRole('button', { name: 'Check now' }).click()
  await expect(news.getByText('Checked 1 series · 1 new chapter.')).toBeVisible({ timeout: 15_000 })
  expect(posted(s, '/api/sources/check-now')).toHaveLength(1)
  // The lists are fetched again once the check is done.
  await expect.poll(() => s.calls.filter((c) => c.method === 'GET' && c.path.startsWith('/api/sources/notifications')).length).toBeGreaterThan(1)

  // beta is a novel source: only novel dramas are offered.
  await page.getByRole('heading', { name: 'Checking for new chapters' }).click()
  const select = news.getByRole('combobox', { name: 'Auto-import into' })
  await expect(select.locator('option')).toHaveText(['None', 'Heaven Novel'])
  await select.selectOption({ label: 'Heaven Novel' })
  await expect.poll(() => posted(s, '/api/sources/tracked/drama').length).toBe(1)
  expect(posted(s, '/api/sources/tracked/drama')[0].body).toEqual({ source: 'beta', series_id: 'b0', drama_id: 11 })
  await expect(select).toHaveValue('11')
  expect(s.unmocked).toEqual([])
})

test('details: test one tier, sign in, forget the sign-in', async ({ page }) => {
  const s = await mockSources(page)
  await mockAccess(page, s)
  const settings = await openManage(page)
  const row = settings.locator('ul.source-cards > li', { hasText: 'Beta Novels' }).first()
  await row.getByRole('button', { name: 'Details: Beta Novels' }).click()
  const access = settings.getByRole('group', { name: 'Access tests and sign-in: Beta Novels' })

  // No page yet: the tests wait for one.
  await expect(access.getByRole('button', { name: 'Static' })).toBeDisabled()
  await access.getByRole('textbox', { name: 'Page on this site' }).fill('https://beta.example/book/1')
  await access.getByRole('button', { name: 'Static' }).click()
  await expect(access.getByText('Static: works.')).toBeVisible({ timeout: 15_000 })
  expect(posted(s, '/api/sources/beta/tier-test')[0].body).toEqual({ tier: 'static', url: 'https://beta.example/book/1' })

  await access.getByRole('button', { name: 'Open sign-in window' }).click()
  await expect(access.getByText('Signed in -- this page is visible.')).toBeVisible({ timeout: 15_000 })
  expect(posted(s, '/api/sources/beta/signin/open')[0].body).toEqual({ url: 'https://beta.example/book/1' })

  await access.getByRole('button', { name: 'Forget Beta Novels sign-in' }).click()
  await access.getByRole('button', { name: 'Confirm forget Beta Novels sign-in' }).click()
  await expect(settings.locator('ul.source-cards > li').filter({ hasText: 'Beta Novels' }).first()).not.toContainText('Signed in')
  expect(posted(s, '/api/sources/beta/signin/forget')[0].body).toEqual({ confirm: true })
  // PC-only calls carry the local header.
  expect(s.unmocked).toEqual([])
})

test('proxy: saved write-only, then cleared', async ({ page }) => {
  const s = await mockSources(page)
  await mockAccess(page, s)
  const settings = await openManage(page, 'network')
  await openProxy(page)
  const proxy = settings.getByTestId('sources-proxy')
  const box = proxy.getByRole('textbox', { name: 'Proxy (none)' })
  await box.fill('socks5://127.0.0.1:1080')
  await expect(proxy.getByRole('button', { name: 'Save proxy' })).toBeDisabled()
  await box.fill('http://user:pw@127.0.0.1:8080')
  await proxy.getByRole('button', { name: 'Save proxy' }).click()
  await expect(proxy.getByText('Proxy saved.')).toBeVisible()
  await expect(proxy.getByRole('textbox', { name: 'Proxy (set)' })).toHaveValue('')
  await proxy.getByRole('button', { name: 'Clear proxy' }).click()
  await expect(proxy.getByText('Proxy cleared.')).toBeVisible()
  expect(posted(s, '/api/sources/settings/proxy').map((c) => c.body)).toEqual([
    { url: 'http://user:pw@127.0.0.1:8080' },
    { url: '' },
  ])
  expect(s.unmocked).toEqual([])
})

test('proxy card: closed the first time like every card after All sites, opening it is remembered', async ({ page }) => {
  const s = await mockSources(page)
  await mockAccess(page, s)
  await openManage(page, 'network')
  const details = page.locator('details.section:has(> summary > .section-title:text-is("Proxy"))')
  await expect(details).not.toHaveAttribute('open', '')
  await expect(details.locator('summary')).toContainText(/none/i)
  await details.locator('summary').click()
  await expect(details).toHaveAttribute('open', '')
  await page.waitForFunction(() => localStorage.getItem('baihe.section.sources.manage.network.proxy') === '1')
  await page.reload()
  await expect(details).toHaveAttribute('open', '')
  // The other Network cards start closed.
  await expect(page.locator('details.section:has(> summary > .section-title:text-is("Site web addresses"))')).not.toHaveAttribute('open', '')
  expect(s.unmocked).toEqual([])
})

test('another device: no Check now, no title link, Manage sources is only a read-only list', async ({ page }) => {
  const s = await mockSources(page, { tracked: TRACKED, local: false })
  await mockAccess(page, s)
  // A member without the Sources import right: Check now and auto-import need it away from the PC.
  await page.route('**/api/auth/me', (r) => r.fulfill({ json: {
    auth_enabled: true, signed_in: true, sign_in_configured: true, zone: 'internet',
    user: { id: 5, email: 'kim@example.com', display_name: 'Kim', is_admin: false, is_local_owner: false },
    permissions: ['library.read', 'lines.read'],
  } }))
  await page.goto('/#/updates')
  const news = page.getByRole('main')
  await page.getByRole('heading', { name: 'Checking for new chapters' }).click()
  await expect(news.getByText('Heaven Book 1 · Beta Novels')).toBeVisible()
  await expect(news.getByRole('button', { name: 'Check now' })).toHaveCount(0)
  await expect(news.getByRole('combobox', { name: 'Auto-import into' })).toHaveCount(0)
  await page.goto('/#/sources?tab=manage')
  await expect(page.locator('.sources-manage-panel')).toHaveCount(0)
  expect(s.calls.some((c) => c.path.includes('sources_chapter_check'))).toBe(false)
  expect(s.unmocked).toEqual([])
})
