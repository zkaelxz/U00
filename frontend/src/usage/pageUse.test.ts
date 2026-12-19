import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as usageApi from '../api/usage'
import { DWELL_MS, resetPageUse, schedulePageCount, usageKey } from './pageUse'

describe('usageKey', () => {
  it('keys on the route name and counts a title stage as its own', () => {
    expect(usageKey({ name: 'jobs', job: 'transcribe_3' })).toBe('jobs')
    expect(usageKey({ name: 'drama', id: 4, stage: 'review' })).toBe('drama:review')
    expect(usageKey({ name: 'drama', id: 4, stage: null })).toBe('drama')
    expect(usageKey({ name: 'drama', id: 4, stage: 'bogus' })).toBe('drama')
  })
})

describe('schedulePageCount', () => {
  const spy = vi.spyOn(usageApi, 'recordPageOpen').mockImplementation(() => undefined)
  beforeEach(() => { vi.useFakeTimers(); spy.mockClear(); resetPageUse() })
  afterEach(() => vi.useRealTimers())

  it('counts one open once, through StrictMode\'s second mount and a re-render with the same name', () => {
    schedulePageCount('read')()
    schedulePageCount('read')
    vi.advanceTimersByTime(DWELL_MS + 10)
    schedulePageCount('read')
    vi.advanceTimersByTime(DWELL_MS + 10)
    expect(spy.mock.calls).toEqual([['read']])
  })

  it('does not count a page that is replaced before it has stayed open', () => {
    const cancel = schedulePageCount('read')
    vi.advanceTimersByTime(DWELL_MS - 100)
    cancel()
    schedulePageCount('comic')
    vi.advanceTimersByTime(DWELL_MS + 10)
    expect(spy.mock.calls).toEqual([['comic']])
  })

  it('counts a page again after another page was counted in between', () => {
    schedulePageCount('library')
    vi.advanceTimersByTime(DWELL_MS + 10)
    schedulePageCount('jobs')
    vi.advanceTimersByTime(DWELL_MS + 10)
    schedulePageCount('library')
    vi.advanceTimersByTime(DWELL_MS + 10)
    expect(spy.mock.calls.map((c) => c[0])).toEqual(['library', 'jobs', 'library'])
  })
})
