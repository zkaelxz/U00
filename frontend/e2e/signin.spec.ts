import { expect, test, type Page } from '@playwright/test'

import { ME, USER, maybeScreenshot, mockAuth } from './authMocks'
import { openNewTitle } from './addBoxMocks'

// Desktop: the sign-in gate (auth on) against mocked /api/auth/* routes.
// Nothing reaches Google; see authMocks.ts.

test.use({ viewport: { width: 1440, height: 900 } })

test('auth off: the app renders as before, no account or Sign out in the You menu, no Login page', async ({ page }) => {
  const s = await mockAuth(page, ME.authOff)
  await page.goto('/#/library')
  await expect(page.getByRole('navigation', { name: 'Main' })).toBeVisible()
  await expect(page.locator('details.you-menu')).toHaveCount(1)
  await expect(page.locator('.you-menu-account')).toHaveCount(0)
  await expect(page.getByRole('link', { name: 'Sign in with Google' })).toHaveCount(0)
  expect(s.unmocked).toEqual([])
})

test('shows Connecting… until /me answers', async ({ page }) => {
  const s = await mockAuth(page, ME.signedOut)
  let release!: () => void
  s.meGate = new Promise<void>((r) => (release = r))
  await page.goto('/#/settings')
  await expect(page.getByRole('status')).toHaveText('Connecting…')
  await expect(page.getByRole('navigation', { name: 'Main' })).toHaveCount(0)
  await maybeScreenshot(page, 'desktop-connecting')
  release()
  await expect(page.getByRole('link', { name: 'Sign in with Google' })).toBeVisible()
  expect(s.unmocked).toEqual([])
})

test('signed out: only the Login page; the button goes to /api/auth/login in the same tab with the return path', async ({ page }) => {
  const s = await mockAuth(page, ME.signedOut)
  await page.goto('/#/settings')
  const button = page.getByRole('link', { name: 'Sign in with Google' })
  await expect(button).toBeVisible()
  await expect(page.getByRole('navigation', { name: 'Main' })).toHaveCount(0)
  await expect(page.getByRole('alert')).toHaveCount(0)
  await expect(button).toHaveAttribute('href', '/api/auth/login?return_to=%2F%23%2Fsettings')
  await expect(button).not.toHaveAttribute('target', '_blank')
  await maybeScreenshot(page, 'desktop-login')
  // mockAuth routes only this page; the redirect needs its own stand-in so nothing reaches the real API.
  const loginUrls: string[] = []
  await page.route('**/api/auth/login**', (route) => {
    loginUrls.push(route.request().url())
    return route.fulfill({ contentType: 'text/html', body: '<h1>Stand-in for Google</h1>' })
  })
  await button.click()
  await expect(page.getByRole('heading', { name: 'Stand-in for Google' })).toBeVisible()
  expect(loginUrls).toHaveLength(1)
  expect(new URL(loginUrls[0]).searchParams.get('return_to')).toBe('/#/settings')
  expect(s.unmocked).toEqual([])
})

test('signed out: after signing in elsewhere, coming back to this tab shows the app', async ({ page }) => {
  const s = await mockAuth(page, ME.signedOut)
  await page.goto('/#/library')
  await expect(page.getByRole('link', { name: 'Sign in with Google' })).toBeVisible()
  s.me = ME.signedIn
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(page.getByRole('navigation', { name: 'Main' })).toBeVisible()
  expect(s.unmocked).toEqual([])
})

test('signed out: "Check again" says "Still not signed in" until the recheck succeeds', async ({ page }) => {
  const s = await mockAuth(page, ME.signedOut)
  await page.goto('/#/library')
  const link = page.getByRole('link', { name: 'Sign in with Google' })
  await expect(link).toHaveAttribute('href', /\/api\/auth\/login\?return_to=/)
  await page.getByRole('button', { name: "Check again" }).click()
  await expect(page.getByText('Still not signed in')).toBeVisible()
  await expect(link).toBeVisible()
  s.me = ME.signedIn
  await page.getByRole('button', { name: "Check again" }).click()
  await expect(page.getByRole('navigation', { name: 'Main' })).toBeVisible()
  expect(s.unmocked).toEqual([])
})

const ERRORS: [string, RegExp][] = [
  ['denied', /Sign-in was cancelled/],
  ['not_allowed', /isn't on this household's list/],
  ['expired', /took too long and expired/],
  ['provider_error', /Google sign-in didn't work just now/],
]

for (const [code, message] of ERRORS) {
  test(`login_error=${code} shows a plain message and is cleared from the address`, async ({ page }) => {
    const s = await mockAuth(page, ME.signedOut)
    await page.goto(`/?login_error=${code}`)
    await expect(page.getByRole('alert')).toHaveText(message)
    await expect(page.getByRole('link', { name: 'Sign in with Google' })).toBeVisible()
    await expect.poll(() => new URL(page.url()).search).toBe('')
    if (code === 'not_allowed') await maybeScreenshot(page, 'desktop-login-error-not-allowed')
    expect(s.unmocked).toEqual([])
  })
}

test("sign-in not set up on the PC: says so, no button", async ({ page }) => {
  const s = await mockAuth(page, ME.notConfigured)
  await page.goto('/')
  await expect(page.getByText("Sign-in isn't set up on the PC yet.")).toBeVisible()
  await expect(page.getByRole('link', { name: 'Sign in with Google' })).toHaveCount(0)
  await maybeScreenshot(page, 'desktop-login-not-configured')
  expect(s.unmocked).toEqual([])
})

test('signed in: the You menu is named for the user and shows the email; Sign out posts with CSRF and returns to Login', async ({ page, context, baseURL }) => {
  await context.addCookies([{ name: 'baihe_csrf', value: 'csrf-token-123', url: baseURL! }])
  const s = await mockAuth(page, ME.signedIn)
  await page.goto('/#/library')
  await expect(page.getByRole('navigation', { name: 'Main' })).toBeVisible()
  const menu = page.locator('details.you-menu')
  await expect(menu.locator('summary')).toHaveAttribute('aria-label', `You: ${USER.display_name}`)
  await expect(menu.locator('summary')).toHaveAttribute('title', USER.display_name!)
  await menu.locator('summary').click()
  await expect(page.getByTestId('user-email')).toHaveText(USER.email!)
  await maybeScreenshot(page, 'desktop-signed-in-menu')
  // Escape closes it.
  await page.keyboard.press('Escape')
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeHidden()
  await menu.locator('summary').click()
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByRole('link', { name: 'Sign in with Google' })).toBeVisible()
  await expect(page.getByRole('navigation', { name: 'Main' })).toHaveCount(0)
  expect(s.logoutHeaders).toHaveLength(1)
  expect(s.logoutHeaders[0]['x-csrf-token']).toBe('csrf-token-123')
  expect(s.logoutHeaders[0]['x-baihe-local']).toBe('1')
  // Someone else signs in in this same tab, which loads a fresh page: nothing the last person left is offered to them.
  await page.evaluate(() => {
    sessionStorage.setItem('baihe.review.draft.1.2', 'x')
    localStorage.setItem('baihe.pref.browse.phoneReads', '{}')
  })
  await page.getByRole('link', { name: 'Sign in with Google' }).click()
  await expect(page.getByRole('heading', { name: 'Stand-in for Google' })).toBeVisible()
  s.me = { ...ME.signedIn, user: { ...USER, id: 8, email: 'sam@example.com', display_name: 'Sam' } }
  await page.goto('/#/library')
  await expect(menu.locator('summary')).toHaveAttribute('aria-label', 'You: Sam')
  expect(await page.evaluate(() => [sessionStorage.getItem('baihe.review.draft.1.2'), localStorage.getItem('baihe.pref.browse.phoneReads')])).toEqual([null, null])
  expect(s.unmocked).toEqual([])
})

test('a 401 mid-visit shows a sign-in overlay above the still-mounted app', async ({ page }) => {
  const s = await mockAuth(page, ME.signedIn)
  s.unauthorizedPaths.add('/api/library/dramas')
  await page.goto('/#/library')
  const overlay = page.getByRole('dialog', { name: "You've been signed out" })
  await expect(overlay).toBeVisible()
  const link = overlay.getByRole('link', { name: 'Sign in with Google' })
  await expect(link).toHaveAttribute('target', '_blank')
  await expect(link).toHaveAttribute('href', '/api/auth/login?return_to=%2F%23%2Flibrary')
  await expect(page.locator('.app-shell')).toHaveCount(1)
  // Escape doesn't dismiss it.
  await page.keyboard.press('Escape')
  await expect(overlay).toBeVisible()
  expect(s.unmocked).toEqual([])
})

test('what a 401 stopped under the overlay comes back when the same person signs in, without a reload', async ({ page }) => {
  const s = await mockAuth(page, ME.signedIn)
  let quickReads = 0
  page.on('request', (r) => {
    if (new URL(r.url()).pathname === '/api/jobs/quick-reads') quickReads += 1
  })
  await page.clock.install()
  await page.goto('/#/library')
  const bell = page.locator('.notify-bell')
  await expect(bell).toHaveCount(1)
  await expect.poll(() => quickReads).toBeGreaterThan(0)
  const stopped = ['/api/notifications', '/api/jobs/quick-reads', '/api/jobs']
  for (const path of stopped) s.unauthorizedPaths.add(path)
  s.me = ME.signedOut
  const refusal = (path: string) => page.waitForResponse((r) => new URL(r.url()).pathname === path && r.status() === 401)
  const refused = Promise.all([refusal('/api/notifications'), refusal('/api/jobs/quick-reads')])
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  // Quick reads are not read on focus: only their timer can bring them a 401.
  await page.clock.runFor(8_000)
  await refused
  const overlay = page.getByRole('dialog', { name: "You've been signed out" })
  await expect(overlay).toBeVisible()
  await expect(bell).toHaveCount(0)
  for (const path of stopped) s.unauthorizedPaths.delete(path)
  s.me = ME.signedIn
  const before = quickReads
  await overlay.getByRole('button', { name: "I've signed in" }).click()
  await expect(overlay).toHaveCount(0)
  await expect(bell).toHaveCount(1)
  await expect.poll(() => quickReads).toBeGreaterThan(before)
  // One read at sign-in is not enough: the timer the refusal stopped has to run again.
  const resumed = quickReads + 1
  await expect.poll(async () => {
    await page.clock.runFor(8_000)
    return quickReads
  }).toBeGreaterThan(resumed)
})

// What the stage forms, the Text page and the Reader tools keep in the browser, beside the text still on screen.
const keepDrafts = (page: Page) => page.evaluate(() => {
  localStorage.setItem('baihe.draft.1.transcribe', JSON.stringify({ v: 1, values: { extraNames: 'Alex' } }))
  localStorage.setItem('baihe.run.translate.text', JSON.stringify({ v: 1, value: 'Typed text' }))
})
const KEPT = ['baihe.draft.1.transcribe', 'baihe.run.translate.text']
const keptDrafts = (page: Page) => page.evaluate(() => Object.keys(localStorage).filter((k) => /^baihe\.(draft|run)\./.test(k)).sort())

test('a 401 with a draft open keeps the draft for the same person signing back in; for someone else the page starts over', async ({ page }) => {
  // + Add, and with it New title, is for sessions that hold library.create.
  const s = await mockAuth(page, { ...ME.signedIn, permissions: [...ME.signedIn.permissions, 'library.create'] })
  // Typing a title asks the duplicate check; whether it fires before the session ends depends on timing.
  await page.route((u) => u.pathname === '/api/dramas/same', (route) => route.fulfill({ json: { items: [] } }))
  await page.goto('/#/library')
  await openNewTitle(page)
  const title = page.getByRole('dialog', { name: 'New title' }).getByLabel('English title')
  await title.fill('Unsaved draft title')
  await keepDrafts(page)
  // The session ends on the server; the next jobs read (on focus) gets the 401.
  s.unauthorizedPaths.add('/api/jobs')
  s.me = ME.signedOut
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  const overlay = page.getByRole('dialog', { name: "You've been signed out" })
  await expect(overlay).toBeVisible()
  await maybeScreenshot(page, 'desktop-signin-overlay')
  await expect(title).toHaveValue('Unsaved draft title')
  // Still signed out: the overlay stays, the Login page doesn't replace it.
  await overlay.getByRole('button', { name: "I've signed in" }).click()
  await expect(overlay).toBeVisible()
  // Signed in in the other tab.
  s.unauthorizedPaths.delete('/api/jobs')
  s.me = ME.signedIn
  await overlay.getByRole('button', { name: "I've signed in" }).click()
  await expect(overlay).toHaveCount(0)
  await expect(title).toHaveValue('Unsaved draft title')
  expect(await keptDrafts(page)).toEqual(KEPT)
  await title.fill('Unsaved draft title, still editable')
  // The session ends again, and this time someone else signs in: the page starts over at the root without the draft.
  s.unauthorizedPaths.add('/api/jobs')
  s.me = ME.signedOut
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(overlay).toBeVisible()
  await page.evaluate(() => {
    sessionStorage.setItem('baihe.review.draft.1.2', 'x')
    // Stands in for the pages that ask to stay, or park the open edit, as the page goes away.
    window.addEventListener('beforeunload', (e) => e.preventDefault())
    const park = () => sessionStorage.setItem('baihe.watch.draft.1', 'x')
    window.addEventListener('pagehide', park)
    document.addEventListener('visibilitychange', park)
  })
  let asked = false
  page.on('dialog', (d) => {
    asked = true
    void d.accept()
  })
  s.unauthorizedPaths.delete('/api/jobs')
  s.me = { ...ME.signedIn, user: { ...USER, id: 8, email: 'sam@example.com', display_name: 'Sam' } }
  const reloaded = page.waitForEvent('load')
  await overlay.getByRole('button', { name: "I've signed in" }).click()
  await reloaded
  await expect(page.locator('details.you-menu summary')).toHaveAttribute('aria-label', 'You: Sam')
  await expect(overlay).toHaveCount(0)
  await expect(title).toHaveCount(0)
  expect(asked).toBe(false)
  expect(await page.evaluate(() => Object.keys(sessionStorage).filter((k) => /draft/.test(k)))).toEqual([])
  expect(await keptDrafts(page)).toEqual([])
  expect(s.loginUrls).toEqual([])
  expect(s.unmocked).toEqual([])
})

test('coming back to a tab: signed out elsewhere shows the overlay with the draft kept; someone else signed in starts the page over', async ({ page }) => {
  const s = await mockAuth(page, { ...ME.signedIn, permissions: [...ME.signedIn.permissions, 'library.create'] })
  await page.goto('/#/library')
  await openNewTitle(page)
  const title = page.getByRole('dialog', { name: 'New title' }).getByLabel('English title')
  await title.fill('Unsaved draft title')
  await page.evaluate(() => sessionStorage.setItem('baihe.review.draft.1.2', 'x'))
  await keepDrafts(page)
  const shown = () => page.evaluate(() => document.dispatchEvent(new Event('visibilitychange', { bubbles: true })))
  const overlay = page.getByRole('dialog', { name: "You've been signed out" })
  s.me = ME.signedOut
  await shown()
  await expect(overlay).toBeVisible()
  await expect(title).toHaveValue('Unsaved draft title')
  s.me = ME.signedIn
  await overlay.getByRole('button', { name: "I've signed in" }).click()
  await expect(overlay).toHaveCount(0)
  await expect(title).toHaveValue('Unsaved draft title')
  expect(await keptDrafts(page)).toEqual(KEPT)
  s.me = { ...ME.signedIn, user: { ...USER, id: 8, email: 'sam@example.com', display_name: 'Sam' } }
  const reloaded = page.waitForEvent('load')
  await shown()
  await reloaded
  await expect(page.locator('details.you-menu summary')).toHaveAttribute('aria-label', 'You: Sam')
  await expect(title).toHaveCount(0)
  expect(await page.evaluate(() => sessionStorage.getItem('baihe.review.draft.1.2'))).toBeNull()
  expect(await keptDrafts(page)).toEqual([])
  expect(s.unmocked).toEqual([])
})

test('a page opened while /me fails after a lapse shows the typed text to nobody, and later only to the person who typed it', async ({ page, context, baseURL }) => {
  const s = await mockAuth(page, ME.signedIn)
  let refused: number | null = null
  await page.route((u) => u.pathname === '/api/auth/me', (route) => {
    if (refused === null) return route.fallback()
    refused += 1
    return route.fulfill({ status: 502, contentType: 'text/html', body: '<h1>Bad gateway</h1>' })
  })
  // The server sets a new token at each sign-in.
  const token = (value: string) => context.addCookies([{ name: 'baihe_csrf', value, url: baseURL! }])
  const box = page.getByLabel('Text to translate')
  const sam = { ...ME.signedIn, user: { ...USER, id: 8, email: 'sam@example.com', display_name: 'Sam' } }
  const you = page.locator('details.you-menu summary')
  for (const [next, signIn, text] of [[ME.signedIn, 'alex-2', 'Typed by Alex'], [sam, 'sam-1', '']] as const) {
    s.me = ME.signedIn
    await token('alex-1')
    await page.goto('/#/translate')
    await box.fill('Typed by Alex')
    s.unauthorizedPaths.add('/api/jobs')
    s.me = ME.signedOut
    await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await expect(page.getByRole('dialog', { name: "You've been signed out" })).toBeVisible()
    s.unauthorizedPaths.delete('/api/jobs')
    s.me = next
    await token(signIn)
    refused = 0
    await page.reload()
    await expect(page.getByRole('status')).toHaveText('Connecting…')
    // Two quick retries later the app opens all the same, without the text.
    await expect(box).toHaveValue('')
    expect(refused).toBeGreaterThanOrEqual(3)
    refused = null
    // Shown again, the page asks at once.
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
    await expect(you).toHaveAttribute('aria-label', `You: ${next.user!.display_name}`)
    // For the same person the page stays as it is; opened again, it has the text. For anyone else it starts over.
    await page.goto('/#/library')
    await page.goto('/#/translate')
    await expect(box).toHaveValue(text)
  }
})

test('another tab signing someone else in starts this page over by itself', async ({ page, context }) => {
  const s = await mockAuth(page, ME.signedIn)
  await page.goto('/#/library')
  await expect(page.locator('details.you-menu summary')).toHaveAttribute('aria-label', 'You: Alex')
  s.me = { ...ME.signedIn, user: { ...USER, id: 8, email: 'sam@example.com', display_name: 'Sam' } }
  const second = await context.newPage()
  await mockAuth(second, s.me)
  const reloaded = page.waitForEvent('load')
  await second.goto('/#/library')
  await reloaded
  await expect(page.locator('details.you-menu summary')).toHaveAttribute('aria-label', 'You: Sam')
  await expect(second.locator('details.you-menu summary')).toHaveAttribute('aria-label', 'You: Sam')
  expect(await page.evaluate(() => [localStorage.getItem('baihe.accountOwner'), sessionStorage.getItem('baihe.accountOwner')])).toEqual(['8', '8'])
})

test('signing out while /me fails, then someone else signing in from the Login page: nothing left behind is offered', async ({ page }) => {
  const s = await mockAuth(page, ME.signedIn)
  let up = false
  await page.route((u) => u.pathname === '/api/auth/me', (route) => (up ? route.fallback() : route.fulfill({ status: 502, contentType: 'text/html', body: '<h1>Bad gateway</h1>' })))
  await page.goto('/#/library')
  await expect(page.getByRole('navigation', { name: 'Main' })).toBeVisible()
  await page.evaluate(() => sessionStorage.setItem('baihe.review.draft.1.2', 'x'))
  await page.locator('details.you-menu summary').click()
  await page.getByRole('button', { name: 'Sign out' }).click()
  await page.getByRole('link', { name: 'Sign in with Google' }).click()
  await expect(page.getByRole('heading', { name: 'Stand-in for Google' })).toBeVisible()
  up = true
  s.me = { ...ME.signedIn, user: { ...USER, id: 8, email: 'sam@example.com', display_name: 'Sam' } }
  await page.goto('/#/library')
  await expect(page.locator('details.you-menu summary')).toHaveAttribute('aria-label', 'You: Sam')
  expect(await page.evaluate(() => sessionStorage.getItem('baihe.review.draft.1.2'))).toBeNull()
  expect(s.unmocked).toEqual([])
})

const PHONE_SITE = { id: 4, name: 'Site A', url: 'https://a.example/list', popular_url: 'https://a.example/list', latest_url: '', lang: 'en' }

/** The phone app with a followed series; `sent` gets the keys of what goes to the PC. */
async function mockPhone(page: Page, sent: string[]) {
  await page.route((u) => u.pathname === '/api/sources/phone-sites', (route) => route.fulfill({ json: [PHONE_SITE] }))
  await page.route((u) => u.pathname === '/api/sources/phone-sync', (route) => {
    sent.push(...(route.request().postDataJSON() as { rows: { key: string }[] }).rows.map((r) => r.key))
    return route.fulfill({ json: { rows: [], seq: 1, reset: false } })
  })
  await page.addInitScript((s) => {
    Object.assign(window, { BaiheShell: { fetchList: () => {} }, __baiheSaveKey: 'k' })
    localStorage.setItem('baihe.pref.browse.phoneTracked', JSON.stringify([{ url: 'https://a.example/s/owl', title: 'Owl Tales', cover: '', known: 1, lastRead: '', at: 5, site: s }]))
  }, PHONE_SITE)
}

test('signing out sends what is only on this phone first: the next person to sign in here clears it', async ({ page }) => {
  await mockAuth(page, ME.signedIn)
  const sent: string[] = []
  await mockPhone(page, sent)
  await page.route((u) => u.pathname === '/api/auth/logout', (route) => { sent.push('signed out'); return route.fallback() })
  await page.goto('/#/library')
  await page.locator('details.you-menu summary').click()
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect.poll(() => sent).toEqual(['t:4:/s/owl', 'signed out'])
})

test('the phone app sends its followed series only once /me has answered', async ({ page }) => {
  await mockAuth(page, ME.signedIn)
  let up = false
  let refused = 0
  await page.route((u) => u.pathname === '/api/auth/me', (route) => {
    if (up) return route.fallback()
    refused += 1
    return route.fulfill({ status: 502, contentType: 'text/html', body: '<h1>Bad gateway</h1>' })
  })
  const sent: string[] = []
  await mockPhone(page, sent)
  await page.goto('/#/following')
  await expect(page.getByTestId('phone-tracked')).toContainText('Owl Tales')
  // The retries leave a sync that does not wait seconds to be sent.
  await expect.poll(() => refused, { timeout: 10_000 }).toBeGreaterThanOrEqual(3)
  expect(sent).toEqual([])
  up = true
  await expect.poll(() => sent, { timeout: 10_000 }).toEqual(['t:4:/s/owl'])
})

test('/me failing (502) then answering: the app at once, then the signed-in user', async ({ page }) => {
  const s = await mockAuth(page, ME.signedIn)
  let meCalls = 0
  await page.route((u) => u.pathname === '/api/auth/me', async (route) => {
    meCalls += 1
    if (meCalls === 1) return route.fulfill({ status: 502, contentType: 'text/html', body: '<h1>Bad gateway</h1>' })
    return route.fallback()
  })
  await page.goto('/#/library')
  await expect(page.getByRole('navigation', { name: 'Main' })).toBeVisible()
  // The retry lands about a second later and the account appears.
  await expect(page.locator('details.you-menu summary')).toHaveAttribute('aria-label', `You: ${USER.display_name ?? USER.email}`, { timeout: 10_000 })
  expect(meCalls).toBe(2)
  expect(s.unmocked).toEqual([])
})

test('/me unavailable: no People and access, and Sign out is still offered', async ({ page, context, baseURL }) => {
  await context.addCookies([{ name: 'baihe_csrf', value: 'csrf-token-123', url: baseURL! }])
  const s = await mockAuth(page, ME.signedIn)
  await page.route((u) => u.pathname === '/api/auth/me', (route) =>
    route.fulfill({ status: 502, contentType: 'text/html', body: '<h1>Bad gateway</h1>' }),
  )
  await page.goto('/#/library')
  await expect(page.getByRole('navigation', { name: 'Main' })).toBeVisible()
  await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'People and access' })).toHaveCount(0)
  const menu = page.locator('details.you-menu')
  await expect(menu.locator('summary')).toHaveAttribute('aria-label', 'You')
  await menu.locator('summary').click()
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByRole('link', { name: 'Sign in with Google' })).toBeVisible()
  await expect(page.getByRole('navigation', { name: 'Main' })).toHaveCount(0)
  expect(s.logoutHeaders).toHaveLength(1)
  expect(s.unmocked).toEqual([])
})

test.describe('at 640px and below', () => {
  test.use({ viewport: { width: 500, height: 800 } })

test('signed in: the Menu button replaces the cogwheel and its drawer stays on screen', async ({ page }) => {
  await mockAuth(page, ME.signedIn)
  await page.goto('/#/library')
  await expect(page.locator('summary[aria-label="Settings and tools"]')).toHaveCount(0)
  const menu = page.getByRole('button', { name: /^(Menu|More)$/ })
  await expect(menu).toBeVisible()
  await expect(page.locator('.app-header .header-end .gear-menu')).toHaveCount(0)
  await maybeScreenshot(page, 'desktop-header')
  await menu.click()
  const drawer = page.getByRole('dialog', { name: 'Main menu' })
  await expect(drawer).toBeVisible()
  const box = (await drawer.boundingBox())!
  expect(box.x).toBeGreaterThanOrEqual(0)
  expect(box.x + box.width).toBeLessThanOrEqual(page.viewportSize()!.width)
  await maybeScreenshot(page, 'desktop-menu-open')
})
})
