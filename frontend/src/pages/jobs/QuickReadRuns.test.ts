import { describe, expect, it } from 'vitest'

import { endedText, runLabel } from './quickReadLabel'

const run = { run_id: 'run-aaaaaaaa', site: 'site.example', chapter: 'series/ch-4', pages_received: 5, pages_left: 3, running_seconds: 9 }

describe('runLabel', () => {
  it('names the site and the chapter', () => {
    expect(runLabel(run)).toBe('site.example / series/ch-4')
  })
  it('falls back when the run came without a link', () => {
    expect(runLabel({ ...run, site: '', chapter: '' })).toBe('A Quick read')
  })
})

describe('endedText', () => {
  const ended = { run_id: 'run-aaaaaaaa', site: 's', chapter: 'c', pages_received: 12, pages_stopped: 0, status: 'done' as const, reason: '', ended_seconds_ago: 300 }
  it('says done with the page count', () => {
    expect(endedText(ended)).toBe('Done, 12 pages, 5 min ago')
  })
  it('adds pages from cache, paid calls and an approximate cost', () => {
    expect(endedText({ ...ended, pages_received: 54, pages_cached: 12, paid_calls: 71, cost_usd: 0.2831 })).toBe(
      'Done, 54 pages (12 from cache), 71 paid calls, about $0.28, 5 min ago',
    )
  })
  it('shows no cost for a run with no paid calls and a floor under one cent', () => {
    expect(endedText({ ...ended, pages_cached: 12, paid_calls: 0, cost_usd: 0 })).toBe('Done, 12 pages (12 from cache), 5 min ago')
    expect(endedText({ ...ended, paid_calls: 1, cost_usd: 0.004 })).toBe('Done, 12 pages, 1 paid call, under $0.01, 5 min ago')
  })
  it('gives no amount for an engine whose price is not known', () => {
    expect(endedText({ ...ended, paid_calls: 14, cost_usd: null })).toBe('Done, 12 pages, 14 paid calls, price not known, 5 min ago')
  })
  it('says how many pages a stop left unread and why', () => {
    expect(endedText({ ...ended, status: 'stopped', pages_stopped: 3, reason: 'Cancelled from the phone.', ended_seconds_ago: 20 })).toBe(
      'Stopped, 3 of 12 pages not read (Cancelled from the phone), just now',
    )
  })
})
