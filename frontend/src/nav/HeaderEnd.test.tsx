import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it, vi } from 'vitest'

import type { JobRecord } from '../types/jobs'
import type { LiveSessionSummary } from '../types/live'

const announce = vi.hoisted(() => vi.fn())
vi.mock('../api/liveFollows', async (orig) => ({ ...(await orig<object>()), announceLiveStarted: announce }))

const { LivePillLink } = await import('./HeaderEnd')
const { livePillSession } = await import('../api/live')

const job = (job_id: string, over: Partial<JobRecord> = {}) => ({ job_id, page: 'live', status: 'running', owned_by_me: true, ...over }) as JobRecord
const own = { session_id: 'a', status: 'running', started_by_me: true, language: 'zh', platform: 'twitch' } as unknown as LiveSessionSummary

it('names the viewer\'s session only while it runs as one of their Live jobs', () => {
  expect(livePillSession([job('a')], own)).toBe(own)
  expect(livePillSession([job('a')], null)).toBeNull()
  expect(livePillSession([], own)).toBeNull()
  expect(livePillSession([job('b')], own)).toBeNull()
  expect(livePillSession([job('a', { status: 'queued' })], own)).toBeNull()
  expect(livePillSession([job('a', { owned_by_me: false })], own)).toBeNull()
  expect(livePillSession([job('a', { page: 'title' })], own)).toBeNull()
})

it('links to the Live page and opens that session when tapped', () => {
  const html = renderToStaticMarkup(<LivePillLink session={own} />)
  expect(html).toContain('href="#/live"')
  expect(html).toMatch(/LIVE<span class="header-live-label">· /)
  const el = LivePillLink({ session: own }) as { props: { onClick: () => void } }
  el.props.onClick()
  expect(announce).toHaveBeenCalledWith('a')
})
