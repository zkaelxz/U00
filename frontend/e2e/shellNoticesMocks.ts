import type { Page } from '@playwright/test'

import { BACKUP_SETTINGS_QUIET, ME, REMOTE_HEALTH_OFF } from './authMocks'
import { json, mockAppShell } from './mockHelpers'

// The three reads behind the app shell's notices on the main PC. Change a field, then reload or run the page's clock
// past the poll, and the page sees the new state.
export interface NoticeState {
  remote: 'off' | 'warn' | 'critical'
  backup: 'failing' | 'same_drive' | null
  /** The month's spend against a $20 warning amount. */
  spend: number
  paidLimit: boolean
}

// The longest message of each kind the server sends (services/remote_health_service.py).
const MESSAGE = {
  warn: "The certificate expires in 13 days and should already have been renewed. Check Caddy's log.",
  critical: 'The certificate has expired. Check that Caddy is running and can reach the certificate authority.',
}

export const TEXT = {
  remoteWarn: 'Remote access needs attention: The certificate expires in 13 days',
  remoteCritical: 'Remote access is not working: The certificate has expired.',
  backup: 'The last automatic backup failed',
  sameDrive: 'Your automatic backups are on the same drive as your library',
  spendNear: "This month's cloud AI spending is close to the warning amount ($17.00 of $20.00, estimated).",
  spendReached: "This month's cloud AI spending has reached the warning amount ($21.00 of $20.00, estimated).",
  paidLimit: "You've reached your monthly spending limit",
}

export async function mockNotices(page: Page, given: Partial<NoticeState>): Promise<{ state: NoticeState; unmocked: string[] }> {
  const state: NoticeState = { remote: 'off', backup: null, spend: 0, paidLimit: false, ...given }
  const unmocked = await mockAppShell(page)
  // The server is shared, and a job another test finished there would add ", 1 new" to the bell's name.
  await page.route((u) => u.pathname === '/api/notifications', (route) => json(route, { items: [] }))
  await page.route((u) => u.pathname === '/api/diagnostics/remote-health', (route) => {
    if (state.remote === 'off') return json(route, REMOTE_HEALTH_OFF)
    const now = Math.floor(Date.now() / 1000)
    const check = { state: state.remote, message: MESSAGE[state.remote] }
    return json(route, { ...REMOTE_HEALTH_OFF, ...check, checked_at: now - 7200, since: now - 7200, certificate: { ...check, days_left: 0 } })
  })
  await page.route((u) => u.pathname === '/api/backups/settings', (route) => json(route, { ...BACKUP_SETTINGS_QUIET, problem: state.backup }))
  await page.route((u) => u.pathname === '/api/settings', async (route) => {
    if (route.request().method() !== 'GET') return route.fallback()
    const response = await route.fetch()
    const body = await response.json()
    return route.fulfill({ response, json: { ...body, month_spend_counted_usd: state.spend, preferences: { ...body.preferences, spend_warning_usd: 20 } } })
  })
  if (state.paidLimit) await page.route(/\/api\/auth\/me$/, (route) => json(route, { ...ME.authOff, paid_limit_reached: true }))
  return { state, unmocked }
}

export const host = (page: Page) => page.getByRole('region', { name: 'Notices' })
export const bars = (page: Page) => host(page).getByRole('status').or(host(page).getByRole('alert'))
