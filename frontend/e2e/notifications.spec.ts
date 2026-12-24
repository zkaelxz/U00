import { type Page } from '@playwright/test'

import { expect, test } from './fixtures'
import { mockJobsApi, sampleJobs } from './jobsMenuMocks'
import { openSettingsGroups } from './settingsNav'
import { guardWrites } from './mockHelpers'
import { translateTab } from './translateTabs'

// Settings > Notifications and the header bell. Every notification
// call is mocked and fulfilled; a catch-all aborts (and records) any other
// non-GET /api call, so nothing is written to the seeded library's .env and
// nothing is sent. NOTIFY_SCREENS_DIR saves review screenshots (not asserted).

const SECRET = 'https://discord.com/api/webhooks/123456789012345678/SECRETtokenABCDEFGHIJKLMNOP'

type Status = {
  discord_configured: boolean
  ntfy_configured: boolean
  ntfy_allow_local: boolean
  send_jobs: boolean
  send_chapters: boolean
  send_remote: boolean
  send_installs: boolean
  show_private_titles: boolean
  pc_name: string
  pc_name_default: string
}

const OFF: Status = {
  discord_configured: false,
  ntfy_configured: false,
  ntfy_allow_local: false,
  send_jobs: true,
  send_chapters: true,
  send_remote: true,
  send_installs: true,
  show_private_titles: false,
  pc_name: '',
  pc_name_default: 'DESKTOP-TEST',
}

async function guard(page: Page): Promise<string[]> {
  const unmocked = await guardWrites(page)
  return unmocked
}

async function mockNotifications(
  page: Page,
  status: Status,
  o: { saveStatus?: number; categoriesStatus?: number; categoriesGate?: Promise<void> } = {},
) {
  const bodies: { url: string; body: unknown }[] = []
  const json = (body: unknown, status = 200) => ({
    status,
    contentType: 'application/json',
    body: JSON.stringify(body),
  })
  await page.route('**/api/settings/notifications**', async (route) => {
    const r = route.request()
    const url = new URL(r.url()).pathname
    if (r.method() === 'GET') return route.fulfill(json(status))
    bodies.push({ url, body: r.postDataJSON() })
    if (url.endsWith('/categories')) {
      if (o.categoriesGate) await o.categoriesGate
      if (o.categoriesStatus && o.categoriesStatus !== 200)
        return route.fulfill(json({ error: { code: 'internal_error', message: 'Boom.' } }, o.categoriesStatus))
      const b = r.postDataJSON() as { jobs?: boolean; chapters?: boolean; remote?: boolean; pc_name?: string }
      status = {
        ...status,
        ...(b.jobs !== undefined ? { send_jobs: b.jobs } : {}),
        ...(b.chapters !== undefined ? { send_chapters: b.chapters } : {}),
        ...(b.remote !== undefined ? { send_remote: b.remote } : {}),
        ...(b.pc_name !== undefined ? { pc_name: b.pc_name } : {}),
      }
      return route.fulfill(json(status))
    }
    if (url.endsWith('/test'))
      return route.fulfill(json({ results: { discord: 'sent', ntfy: status.ntfy_configured ? 'failed' : 'not_configured' } }))
    const channel = url.split('/')[4] as 'discord' | 'ntfy'
    if (o.saveStatus && o.saveStatus !== 200)
      return route.fulfill(json({ error: { code: 'forbidden', message: 'Not allowed.' } }, o.saveStatus))
    const configured = !url.endsWith('/clear')
    status = { ...status, [`${channel}_configured`]: configured }
    return route.fulfill(json({ channel, configured }))
  })
  return bodies
}

async function open(page: Page) {
  await page.goto('/#/settings')
  await openSettingsGroups(page, 'Alerts and connections')
  const section = page.getByRole('region', { name: 'Notifications' })
  await expect(section).toBeVisible()
  return section
}

test('set a Discord webhook, send a test, then clear it; the address is never shown back', async ({ page }) => {
  const unmocked = await guard(page)
  const bodies = await mockNotifications(page, OFF)
  const section = await open(page)

  await expect(section.locator('.card-meta')).toHaveText('On: Pop-up on this PC')
  await expect(section.getByTestId('notify-discord')).toHaveText('Missing')
  await expect(section.getByRole('button', { name: 'Send test' })).toBeDisabled()
  await expect(section.locator('#notify-intro-tip')).toContainText('Set up Discord or ntfy first to send a test.')

  await expect(section.getByRole('textbox', { name: /address/ })).toHaveCount(0) // forms open one row at a time
  await expect(section.getByTestId('ntfy-local-note')).toHaveCount(0)
  await section.getByRole('button', { name: 'Set up ntfy' }).click()
  await expect(section.getByTestId('ntfy-local-note')).toContainText('BAIHE_NTFY_ALLOW_LOCAL=1')
  await section.getByRole('button', { name: 'Set up Discord' }).click()

  const input = section.getByRole('textbox', { name: 'Discord webhook address' })
  await expect(input).toHaveAttribute('type', 'password')
  await input.fill(SECRET)
  await section.getByRole('button', { name: 'Save Discord address' }).click()
  await section.getByRole('button', { name: 'Confirm save Discord address' }).click()
  await expect(section.getByTestId('notify-discord')).toHaveText('Set')
  await expect(section.locator('.card-meta')).toHaveText('On: Pop-up on this PC, Discord')
  await expect(input).toHaveValue('')
  await expect(section.getByText('Saved.')).toBeVisible()
  expect(bodies[0]).toEqual({ url: '/api/settings/notifications/discord', body: { value: SECRET, confirm: true } })
  expect(await page.content()).not.toContain('SECRETtoken')

  await section.getByRole('button', { name: 'Send test' }).click()
  await expect(section.getByTestId('notify-test-result')).toHaveText('Discord: sent.')

  await section.getByRole('button', { name: 'Clear Discord address' }).click()
  await section.getByRole('button', { name: 'Confirm clear Discord address' }).click()
  await expect(section.getByTestId('notify-discord')).toHaveText('Missing')
  expect(bodies.map((b) => b.url)).toEqual([
    '/api/settings/notifications/discord',
    '/api/settings/notifications/test',
    '/api/settings/notifications/discord/clear',
  ])
  expect(unmocked).toEqual([])
})

test('a refused save explains key writes and keeps nothing', async ({ page }) => {
  const unmocked = await guard(page)
  await mockNotifications(page, { ...OFF, ntfy_configured: true, ntfy_allow_local: true }, { saveStatus: 403 })
  const section = await open(page)
  await expect(section.getByTestId('notify-ntfy')).toHaveText('Set')
  await section.getByRole('button', { name: 'Replace ntfy' }).click()
  await expect(section.getByTestId('ntfy-local-note')).toContainText('is allowed')
  const input = section.getByRole('textbox', { name: 'ntfy topic address' })
  await input.fill('https://ntfy.sh/secret-topic-name')
  await section.getByRole('button', { name: 'Save ntfy address' }).click()
  await section.getByRole('button', { name: 'Confirm save ntfy address' }).click()
  await expect(section.getByText(/Change this on the Baihe PC, with saving keys allowed/)).toBeVisible()
  await expect(input).toHaveValue('')
  expect(await page.content()).not.toContain('secret-topic-name')
  expect(unmocked).toEqual([])
})

test('away from the PC the section is left out and makes no notification calls', async ({ page }) => {
  const unmocked = await guard(page)
  const calls: string[] = []
  await page.route('**/api/settings/notifications**', (route) => {
    calls.push(route.request().url())
    return route.abort()
  })
  await page.route('**/api/meta', async (route) => {
    const resp = await route.fetch()
    const body = await resp.json()
    return route.fulfill({ response: resp, json: { ...body, local: false } })
  })
  await page.goto('/#/settings')
  await expect(page.getByRole('tab', { name: 'Alerts and connections' })).toHaveCount(0)
  await expect(page.getByRole('region', { name: 'Notifications' })).toHaveCount(0)
  expect(calls).toEqual([])
  expect(unmocked).toEqual([])
})

test('What to send: each switch saves at once, sending only what changed', async ({ page }) => {
  const unmocked = await guard(page)
  let release!: () => void
  const gate = new Promise<void>((r) => (release = r))
  const bodies = await mockNotifications(page, { ...OFF, discord_configured: true, send_chapters: false }, { categoriesGate: gate })
  const section = await open(page)
  const group = section.getByRole('group', { name: 'What to send' })
  const jobs = group.getByRole('switch', { name: 'Jobs finished, failed or waiting for you' })
  const chapters = group.getByRole('switch', { name: 'New chapters found' })
  await expect(jobs).toBeChecked()
  await expect(chapters).not.toBeChecked()
  await expect(section.locator('#notify-categories-tip')).toContainText('The Alerts button at the top of the page always lists every event.')
  await expect(section.locator('#notify-intro-tip')).toContainText('have new chapters')

  await jobs.click()
  // Saving: both switches wait for the answer.
  await expect(jobs).not.toBeChecked()
  await expect(jobs).toBeDisabled()
  await expect(chapters).toBeDisabled()
  release()
  await expect(jobs).toBeEnabled()
  await expect(jobs).not.toBeChecked()

  await chapters.click()
  await expect(chapters).toBeChecked()
  await expect(chapters).toBeEnabled()
  if (process.env.NOTIFY_SCREENS_DIR) {
    await page.setViewportSize({ width: 1440, height: 900 })
    await section.screenshot({ path: `${process.env.NOTIFY_SCREENS_DIR.replace(/\/$/, '')}/settings-notifications-desktop.png` })
  }
  expect(bodies).toEqual([
    { url: '/api/settings/notifications/categories', body: { jobs: false } },
    { url: '/api/settings/notifications/categories', body: { chapters: true } },
  ])
  expect(unmocked).toEqual([])
})

test('PC name saves when the field is left, only if it changed', async ({ page }) => {
  const unmocked = await guard(page)
  const bodies = await mockNotifications(page, { ...OFF, discord_configured: true })
  const section = await open(page)
  const name = section.getByPlaceholder('DESKTOP-TEST')
  await name.focus()
  await name.blur()
  await name.fill('  Desk PC ')
  await name.press('Enter')
  await expect(section.getByRole('status').filter({ hasText: 'Saved' })).toBeVisible()
  await expect(name).toHaveValue('Desk PC')
  await name.focus()
  await name.blur()
  expect(bodies).toEqual([{ url: '/api/settings/notifications/categories', body: { pc_name: 'Desk PC' } }])
  expect(unmocked).toEqual([])
})

test('What to send: a failed save puts the switch back and says so', async ({ page }) => {
  const unmocked = await guard(page)
  await mockNotifications(page, OFF, { categoriesStatus: 500 })
  const section = await open(page)
  const jobs = section.getByRole('switch', { name: 'Jobs finished, failed or waiting for you' })
  await expect(jobs).toBeChecked()
  await jobs.click()
  await expect(section.getByRole('alert')).toBeVisible()
  await expect(jobs).toBeChecked()
  await expect(jobs).toBeEnabled()
  expect(unmocked).toEqual([])
})

// ---- header bell ----

const NOW = () => Math.floor(Date.now() / 1000)

type BellItem = { id: number; at: number; kind: string; text: string; target?: Record<string, unknown>; job_id?: string }

async function mockBell(page: Page, items: BellItem[]) {
  const state = { items, calls: 0 }
  await page.route((u) => u.pathname === '/api/notifications', (route) => {
    state.calls += 1
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: state.items }) })
  })
  return state
}

test('header bell: unread count, the list, and opening marks them seen', async ({ page }) => {
  const unmocked = await guard(page)
  const now = NOW()
  const bell = await mockBell(page, [
    { id: 3, at: now - 120, kind: 'chapters', text: '2 new chapters found for Signal' },
    { id: 2, at: now - 3 * 3600, kind: 'job_failed', text: 'Translate failed: Signal' },
    { id: 1, at: now - 4 * 3600, kind: 'job_done', text: 'Transcribe finished: Signal' },
  ])
  await page.goto('/#/library')
  const button = page.getByRole('button', { name: 'Alerts, 3 new' })
  await expect(button).toBeVisible()
  await expect(page.getByTestId('notify-count')).toHaveText('3')

  await button.click()
  const panel = page.getByRole('region', { name: 'Recent alerts' })
  await expect(panel).toBeVisible()
  const rows = panel.getByRole('listitem')
  await expect(rows).toHaveCount(3)
  await expect(rows.nth(0)).toContainText('New chapters')
  await expect(rows.nth(0)).toContainText('2 new chapters found for Signal')
  await expect(rows.nth(0)).toContainText('2 min ago')
  await expect(rows.nth(1)).toContainText('Failed')
  await expect(rows.nth(1)).toContainText('3 h ago')
  await expect(rows.nth(2)).toContainText('Done')
  await expect(rows.nth(0).locator('.notify-new')).toHaveText('New') // unread when opened
  await expect(panel.locator('.notify-new')).toHaveCount(3)
  await expect(panel.getByText('Cleared when Baihe restarts. Jobs keeps the record.')).toBeVisible()
  // Opening marked them seen.
  await expect(page.getByRole('button', { name: 'Alerts', exact: true })).toHaveAttribute('aria-expanded', 'true')
  await expect(page.getByTestId('notify-count')).toHaveCount(0)
  if (process.env.NOTIFY_SCREENS_DIR) {
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.screenshot({ path: `${process.env.NOTIFY_SCREENS_DIR.replace(/\/$/, '')}/bell-desktop.png` })
  }

  // Escape closes and hands focus back.
  await page.keyboard.press('Escape')
  await expect(panel).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Alerts', exact: true })).toBeFocused()

  // Reopening (and a reload) shows nothing new; items stay listed.
  await page.reload()
  const plain = page.getByRole('button', { name: 'Alerts', exact: true })
  await expect(plain).toBeVisible()
  await expect(page.getByTestId('notify-count')).toHaveCount(0)
  await plain.click()
  await expect(panel.getByRole('listitem')).toHaveCount(3)
  await expect(panel.locator('.notify-new')).toHaveCount(0)
  // A click elsewhere closes it.
  await page.locator('.app-brand, .rail-brand').click()
  await expect(panel).toHaveCount(0)

  // A new event shows up when the window regains focus.
  bell.items = [{ id: 4, at: NOW(), kind: 'job_done', text: 'Export finished: Signal' }, ...bell.items]
  const before = bell.calls
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(page.getByRole('button', { name: 'Alerts, 1 new' })).toBeVisible()
  expect(bell.calls).toBeGreaterThan(before)
  expect(unmocked).toEqual([])
})

test('header bell: a waiting row opens the place it names, and a row without a target has no link', async ({ page }) => {
  const unmocked = await guard(page)
  await mockBell(page, [
    { id: 2, at: NOW() - 60, kind: 'waiting', text: 'Waiting for you: 12 glossary names to review - Signal', target: { page: 'glossary', drama_id: 1 } },
    { id: 1, at: NOW() - 120, kind: 'waiting', text: 'Waiting for you: An episode is done.', target: { page: 'somewhere', drama_id: 1 } },
  ])
  await page.goto('/#/library')
  await page.getByRole('button', { name: /^Alerts/ }).click()
  const rows = page.getByRole('region', { name: 'Recent alerts' }).getByRole('listitem')
  await expect(rows.nth(0)).toContainText('Waiting')
  await expect(rows.nth(0)).toContainText('12 glossary names to review - Signal')
  await expect(rows.nth(1).getByRole('link')).toHaveCount(0) // a target the page does not know
  const open = rows.nth(0).getByRole('link', { name: 'Open' })
  await expect(open).toHaveAttribute('href', '#/drama/1/translate?tab=glossary')
  await expect(open).toHaveAttribute('title', 'Open the Glossary tab of this title')
  await open.click()
  await expect(page).toHaveURL(/#\/drama\/1\/translate\?tab=glossary$/)
  await expect(translateTab(page, 'glossary')).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByRole('region', { name: 'Recent alerts' })).toHaveCount(0)
  expect(unmocked).toEqual([])
})

test('header bell: a failed job opens its own details, and the footer opens Jobs', async ({ page }) => {
  const unmocked = await guard(page)
  const failed = sampleJobs().find((j) => j.status === 'error')!
  await mockJobsApi(page, sampleJobs(), true)
  await mockBell(page, [{ id: 1, at: NOW() - 60, kind: 'job_failed', text: 'Failed: Translation', job_id: failed.job_id }])
  await page.goto('/#/library')
  const bell = page.getByRole('button', { name: /^Alerts/ })
  const panel = page.getByRole('region', { name: 'Recent alerts' })
  await bell.click()
  await panel.getByRole('listitem').getByRole('link', { name: 'See details' }).click()
  await expect(page).toHaveURL(new RegExp(`#/jobs\\?job=${failed.job_id}$`))
  await expect(page.getByTestId(`job-details-${failed.job_id}`)).toBeInViewport()
  await expect(panel).toHaveCount(0)

  await page.goto('/#/library')
  await bell.click()
  await panel.getByRole('link', { name: 'Open Jobs' }).click()
  await expect(page).toHaveURL(/#\/jobs$/)
  await expect(panel).toHaveCount(0)
  expect(unmocked).toEqual([])
})

test('header bell: loading and a failed read are said, never as an empty list, and opening it again reads again', async ({ page }) => {
  const unmocked = await guard(page)
  const empty = 'Nothing new. Finished, failed and waiting jobs show up here.'
  let answer!: (status: number) => void
  let asked = 0
  await page.route((u) => u.pathname === '/api/notifications', async (route) => {
    asked += 1
    const status = await new Promise<number>((r) => (answer = r))
    return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(status === 200 ? { items: [] } : { error: { code: 'internal_error', message: 'Boom.' } }) })
  })
  await page.goto('/#/library')
  const bell = page.getByRole('button', { name: 'Alerts', exact: true })
  const panel = page.getByRole('region', { name: 'Recent alerts' })
  await bell.click()
  await expect(panel.getByText('Loading…')).toBeVisible()
  await expect(panel.getByText(empty)).toHaveCount(0)
  answer(500)
  await expect(panel.getByText('Could not load alerts.')).toBeVisible()
  await expect(panel.getByText(empty)).toHaveCount(0)

  await bell.click()
  await expect(panel).toHaveCount(0)
  const before = asked
  await bell.click()
  await expect(panel.getByText('Loading…')).toBeVisible()
  await expect.poll(() => asked).toBe(before + 1)
  answer(200)
  await expect(panel.getByText(empty)).toBeVisible()
  expect(unmocked).toEqual([])
})

test('header bell: the count stops at 99+', async ({ page }) => {
  const unmocked = await guard(page)
  await mockBell(page, Array.from({ length: 120 }, (_, i) => ({ id: 120 - i, at: NOW() - i, kind: 'job_done', text: `Finished: Export ${i}` })))
  await page.goto('/#/library')
  await expect(page.getByRole('button', { name: 'Alerts, 120 new' })).toBeVisible()
  await expect(page.getByTestId('notify-count')).toHaveText('99+')
  expect(unmocked).toEqual([])
})

test('header bell: empty list, and hidden when the list is refused', async ({ page }) => {
  const unmocked = await guard(page)
  await mockBell(page, [])
  await page.goto('/#/library')
  const button = page.getByRole('button', { name: 'Alerts', exact: true })
  await button.click()
  const panel = page.getByRole('region', { name: 'Recent alerts' })
  await expect(panel.getByText('Nothing new. Finished, failed and waiting jobs show up here.')).toBeVisible()
  await expect(panel.getByRole('listitem')).toHaveCount(0)

  await page.route((u) => u.pathname === '/api/notifications', (route) =>
    route.fulfill({ status: 403, contentType: 'application/json', body: JSON.stringify({ error: { code: 'forbidden', message: 'Not allowed.' } }) }),
  )
  await page.reload()
  await expect(page.locator('details.you-menu > summary')).toBeVisible()
  await expect(page.getByRole('button', { name: /^Alerts/ })).toHaveCount(0)
  expect(unmocked).toEqual([])
})

test('header bell: fits the one-row header at 1280px, and its panel stays on screen at 1024px', async ({ page }) => {
  const unmocked = await guard(page)
  await mockBell(page, [{ id: 1, at: NOW() - 30, kind: 'job_done', text: 'Transcribe finished: Signal' }])
  for (const width of [1280, 1024]) {
    await page.setViewportSize({ width, height: 800 })
    await page.goto('/#/library')
    const bell = page.getByRole('button', { name: /^Alerts/ })
    await expect(bell).toBeVisible()
    const b = (await bell.boundingBox())!
    // The header is a single row of icons beside the left rail, so the bell sits at the top of the page.
    expect(b.y).toBeLessThan(80)
    await bell.click()
    const p = (await page.getByRole('region', { name: 'Recent alerts' }).boundingBox())!
    expect(p.x).toBeGreaterThanOrEqual(0)
    expect(p.x + p.width).toBeLessThanOrEqual(width)
    await page.keyboard.press('Escape')
  }
  expect(unmocked).toEqual([])
})

test('on the boot service the pop-up switch says it can\'t show, and the summary leaves it out', async ({ page }) => {
  await guard(page)
  await mockNotifications(page, OFF)
  await page.route(/\/api\/settings$/, async (route) => {
    if (route.request().method() !== 'GET') return route.fallback()
    const res = await route.fetch()
    return route.fulfill({ response: res, json: { ...(await res.json()), desktop_popups: false } })
  })
  const section = await open(page)
  await expect(section.getByText('Baihe is running as the Windows boot service')).toBeVisible()
  await expect(section.locator('.card-meta')).toHaveText('Off')
})
