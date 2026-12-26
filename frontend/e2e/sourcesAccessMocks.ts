import type { Page, Route } from '@playwright/test'

import { DRAMAS } from './sourcesImportMocks'
import { stageHealth, type MockState } from './sourcesMocks'
import { json } from './mockHelpers'

// Mocks for Check now, the tracked-series drama link, sign-in, per-tier
// tests and the proxy, on top of sourcesMocks.ts (call after mockSources:
// later routes take precedence over its guards). Nothing reaches a server.

export const TRACKED = [
  { source: 'beta', series_id: 'b0', title: 'Heaven Book 1', url: 'https://beta.example/b', drama_id: null, last_checked: null, last_check_error: null },
]

interface AccessMockState {
  check: 'none' | 'running' | 'done'
  signin: 'none' | 'running' | 'done'
  tier: 'none' | 'running' | 'done'
  tierBody: Record<string, unknown>
  // "Check now" on Beta: every part answers, apart from one the check could not try.
  stages: 'none' | 'running' | 'done'
  // Seconds the app has paused the site for, as that check found it.
  stagesPause: number | null
  proxyConfigured: boolean
  hasSignin: boolean
}

const idle = (route: Route) => json(route, { job_id: '', status: 'idle', progress: 0, message: '', result: null })

export async function mockAccess(page: Page, s: MockState, over: Partial<AccessMockState> = {}): Promise<AccessMockState> {
  const m: AccessMockState = {
    check: 'none', signin: 'none', tier: 'none', stages: 'none', stagesPause: null, proxyConfigured: false, hasSignin: true,
    tierBody: { kind: 'tier_test', source: 'beta', tier: 'static', ok: true, reason: null, detail: '' },
    ...over,
  }
  const record = (route: Route) => {
    const req = route.request()
    const url = new URL(req.url())
    let body: unknown = undefined
    try {
      body = req.postDataJSON()
    } catch {
      body = req.postData()
    }
    s.calls.push({ method: req.method(), path: url.pathname + url.search, body })
  }

  await page.route(/\/api\/library\/dramas(\?.*)?$/, (route) => json(route, { items: DRAMAS, count: DRAMAS.length }))

  await page.route(/\/api\/sources\/check-now$/, (route) => {
    record(route)
    m.check = 'running'
    return json(route, { job_id: 'sources_chapter_check' })
  })
  await page.route(/\/api\/sources\/jobs\/sources_chapter_check\/result$/, (route) => {
    record(route)
    if (m.check === 'none') return idle(route)
    if (m.check === 'running') {
      m.check = 'done'
      return json(route, { job_id: 'sources_chapter_check', status: 'running', progress: 0.5, message: 'Checking Heaven Book 1 (1/1)', result: null })
    }
    return json(route, {
      job_id: 'sources_chapter_check', status: 'done', progress: 1, message: null,
      result: { checked: 1, new: 1, errors: {}, queued: [] },
    })
  })
  await page.route(/\/api\/sources\/tracked\/drama$/, (route) => {
    record(route)
    const body = route.request().postDataJSON() as { source: string; series_id: string; drama_id: number | null }
    s.tracked = (s.tracked as typeof TRACKED).map((t) =>
      t.source === body.source && t.series_id === body.series_id ? { ...t, drama_id: body.drama_id } : t)
    return json(route, s.tracked)
  })

  await page.route(/\/api\/sources\/beta\/signin\/open$/, (route) => {
    record(route)
    m.signin = 'running'
    return json(route, { job_id: 'sources_signin_beta' })
  })
  await page.route(/\/api\/sources\/jobs\/sources_signin_beta\/result$/, (route) => {
    record(route)
    if (m.signin === 'none') return idle(route)
    if (m.signin === 'running') {
      m.signin = 'done'
      return json(route, { job_id: 'sources_signin_beta', status: 'running', progress: 0.1, message: 'Waiting', result: null })
    }
    m.hasSignin = true
    return json(route, {
      job_id: 'sources_signin_beta', status: 'done', progress: 1, message: null,
      result: { kind: 'signin', source: 'beta', ok: true, message: 'Signed in -- this page is visible.', lines: ['Signed-in browser: works'], has_saved_signin: true },
    })
  })
  await page.route(/\/api\/sources\/beta\/signin\/forget$/, (route) => {
    record(route)
    m.hasSignin = false
    return json(route, { source: 'beta', forgotten: true, has_saved_signin: false })
  })
  await page.route(/\/api\/sources\/beta\/tier-test$/, (route) => {
    record(route)
    m.tier = 'running'
    return json(route, { job_id: 'sources_tiertest_beta' })
  })
  await page.route(/\/api\/sources\/jobs\/sources_tiertest_beta\/result$/, (route) => {
    record(route)
    if (m.tier === 'none') return idle(route)
    if (m.tier === 'running') {
      m.tier = 'done'
      return json(route, { job_id: 'sources_tiertest_beta', status: 'running', progress: 0.1, message: 'Testing...', result: null })
    }
    return json(route, { job_id: 'sources_tiertest_beta', status: 'done', progress: 1, message: null, result: m.tierBody })
  })
  const betaHealth = (retryAfter: number | null) => ({
    light: 'green', consecutive_failures: 0, last_success: Date.now() / 1000, last_failure: null, last_error_type: null,
    last_error_category: null, last_latency: 0.4, unavailable_until: null, retry_after: retryAfter,
    stages: stageHealth({ last_success: Date.now() / 1000 }),
  })
  await page.route(/\/api\/sources\/beta\/health\/reset$/, (route) => {
    record(route)
    return json(route, betaHealth(null))
  })
  await page.route(/\/api\/sources\/beta\/health\/check$/, (route) => {
    record(route)
    m.stages = 'running'
    return json(route, { job_id: 'sources_stagecheck_beta' })
  })
  await page.route(/\/api\/sources\/jobs\/sources_stagecheck_beta\/result$/, (route) => {
    record(route)
    if (m.stages === 'none') return idle(route)
    if (m.stages === 'running') {
      m.stages = 'done'
      return json(route, { job_id: 'sources_stagecheck_beta', status: 'running', progress: 0.5, message: 'Checking the site...', result: null })
    }
    return json(route, {
      job_id: 'sources_stagecheck_beta', status: 'done', progress: 1, message: null,
      result: {
        kind: 'stage_check', source: 'beta', notes: { search: 'Not checked: this site needs more than one request here.' },
        health: betaHealth(m.stagesPause),
      },
    })
  })
  await page.route(/\/api\/sources\/settings\/proxy$/, (route) => {
    record(route)
    const body = route.request().postDataJSON() as { url: string }
    m.proxyConfigured = !!body.url.trim()
    return json(route, {
      pace_min_delay: 3, pace_max_delay: 8, max_concurrent: 1, max_retries: 3,
      session_break_min_requests: 8, session_break_max_requests: 20,
      session_break_min_delay: 30, session_break_max_delay: 90,
      cache_mode: 'keep_originals', cache_max_mb: 0, check_interval_hours: 24,
      auto_queue_new_chapters: false, demo_source_enabled: false, extraction_diagnostics: false, import_allowed_hosts: [],
      proxy_configured: m.proxyConfigured,
      cache_modes: ['none', 'temporary', 'keep_originals', 'keep_translated', 'keep_both'],
      extension_sites: [],
      cache: { entries: 120, bytes: 45_200_000 },
    })
  })
  return m
}

// The proxy is the first card of the Network tab, so it starts open; open it only if closed.
export async function openProxy(page: Page) {
  const details = page.locator('details.section:has(> summary > .section-title:text-is("Proxy"))')
  if (!(await details.evaluate((el) => (el as HTMLDetailsElement).open))) {
    await details.locator('summary').click()
  }
  return details
}
