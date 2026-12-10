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
  it('says how many pages a stop left unread and why', () => {
    expect(endedText({ ...ended, status: 'stopped', pages_stopped: 3, reason: 'Cancelled from the phone.', ended_seconds_ago: 20 })).toBe(
      'Stopped, 3 of 12 pages not read (Cancelled from the phone), just now',
    )
  })
})
