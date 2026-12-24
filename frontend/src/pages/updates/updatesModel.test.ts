import { describe, expect, it } from 'vitest'

import type { LiveFollow } from '../../types/live'
import type { SourceNotification, TrackedSeries } from '../../types/sources'
import { buildUpdates, dayHeading, filterUpdates, groupByDay, upToDateRows, withNewText } from './updatesModel'

const note = (id: number, series: string, at: number, extra: Partial<SourceNotification> = {}): SourceNotification => ({
  id, source: 'mh', series_id: series, chapter_id: `c${id}`, title: null, created_at: at, dismissed: false, ...extra,
})
const follow = (id: number, extra: Partial<LiveFollow> = {}): LiveFollow => ({
  id, channel: '@a', channel_name: 'Anvil', nickname: '', mode: 'notify', auto_check: false, poll_minutes: 60,
  last_checked_at: 100, state: 'live', last_status: '', starts_at: null, live_now: true, stream_title: 'Late chat',
  checking: false, mine: true, created_at: 1, options: {} as LiveFollow['options'], avatar_url: '', ...extra,
})
const tracked = [{ source: 'mh', series_id: 's1', title: 'Tracked name' }] as TrackedSeries[]
const display = (s: string) => s.toUpperCase()

describe('buildUpdates', () => {
  it('puts chapters and channels in one list, newest first', () => {
    const items = buildUpdates([note(1, 's1', 50), note(2, 's2', 300)], tracked, [follow(1, { last_checked_at: 200 })], display)
    expect(items.map((i) => i.key)).toEqual(['chapter:mh:s2', 'live:1', 'chapter:mh:s1'])
  })

  it('folds a series’ chapters into one row at its newest time and counts them', () => {
    const items = buildUpdates([note(1, 's1', 50), note(2, 's1', 80), note(3, 's1', 60)], tracked, [], display)
    expect(items).toHaveLength(1)
    expect(items[0]).toMatchObject({ at: 80, title: 'Tracked name', count: 3, sourceName: 'MH' })
  })

  it('starts Read at the oldest unseen chapter of a folded series', () => {
    const items = buildUpdates([note(1, 's1', 80), note(2, 's1', 50), note(3, 's1', 60)], tracked, [], display)
    expect(items[0]).toMatchObject({ firstChapterId: 'c2' })
  })

  it('names a single chapter and falls back to the series id for an unknown title', () => {
    const items = buildUpdates([note(1, 'zz', 5)], [], [], display)
    expect(items[0]).toMatchObject({ title: 'zz', count: 1 })
  })

  it('leaves out dismissed chapters, other people’s channels and channels that are not live or scheduled', () => {
    const items = buildUpdates(
      [note(1, 's1', 5, { dismissed: true })],
      tracked,
      [follow(1, { mine: false }), follow(2, { state: 'not_live' }), follow(3, { state: 'error' }), follow(4, { state: 'upcoming', stream_title: '' })],
      display,
    )
    expect(items.map((i) => i.key)).toEqual(['live:4'])
    expect(items[0]).toMatchObject({ detail: 'Scheduled stream', state: 'upcoming' })
  })
})

describe('filters and day headings', () => {
  const kindOf = (source: string) => (source === 'nv' ? 'novels' : 'comics')
  const items = buildUpdates([note(1, 's1', 300), note(2, 's2', 200, { source: 'nv' })], tracked, [follow(1, { last_checked_at: 100 })], display, kindOf)

  it('carries every notification id of a folded series so one dismiss clears them all', () => {
    const folded = buildUpdates([note(1, 's1', 50), note(2, 's1', 80)], tracked, [], display)
    expect(folded[0]).toMatchObject({ kind: 'chapter', ids: [1, 2] })
  })

  it('narrows to comics, novels or channels', () => {
    expect(filterUpdates(items, 'all')).toHaveLength(3)
    expect(filterUpdates(items, 'comics').map((i) => i.key)).toEqual(['chapter:mh:s1'])
    expect(filterUpdates(items, 'novels').map((i) => i.key)).toEqual(['chapter:nv:s2'])
    expect(filterUpdates(items, 'channels').map((i) => i.key)).toEqual(['live:1'])
  })

  it('heads rows Today, Yesterday, This week and Earlier by local day', () => {
    const noon = new Date(2026, 10, 30, 12).getTime()
    const at = (daysBack: number) => new Date(2026, 10, 30 - daysBack, 9).getTime() / 1000
    expect([0, 1, 3, 6, 7].map((d) => dayHeading(at(d), noon))).toEqual(['Today', 'Yesterday', 'This week', 'This week', 'Earlier'])
    const rows = [0, 0, 1, 9].map((d, i) => ({ ...items[0], key: `k${i}`, at: at(d) }))
    expect(groupByDay(rows, noon).map((g) => [g.heading, g.items.length])).toEqual([['Today', 2], ['Yesterday', 1], ['Earlier', 1]])
  })
})

describe('up to date and the new count', () => {
  const kindOf = (source: string) => (source === 'nv' ? 'novels' : 'comics')
  const all = [
    ...tracked,
    { source: 'nv', series_id: 'n1', title: '' },
    { source: 'mh', series_id: 's3', title: 'Quiet one' },
  ] as TrackedSeries[]

  it('lists every tracked series with nothing new, in tracked order, and none that has a new row', () => {
    const items = buildUpdates([note(1, 's1', 50)], all, [follow(1)], display, kindOf)
    const rows = upToDateRows(all, items, display, kindOf)
    expect(rows.map((r) => [r.key, r.title, r.sourceName, r.sourceKind])).toEqual([
      ['nv:n1', 'n1', 'NV', 'novels'],
      ['mh:s3', 'Quiet one', 'MH', 'comics'],
    ])
  })

  it('a series whose new chapters were all dismissed is up to date again', () => {
    const items = buildUpdates([note(1, 's1', 50, { dismissed: true })], all, [], display, kindOf)
    expect(upToDateRows(all, items, display, kindOf).map((r) => r.key)).toContain('mh:s1')
  })

  it('narrows with the same filters, and Channels hides them all', () => {
    const rows = upToDateRows(all, [], display, kindOf)
    expect(filterUpdates(rows, 'novels').map((r) => r.key)).toEqual(['nv:n1'])
    expect(filterUpdates(rows, 'comics').map((r) => r.key)).toEqual(['mh:s1', 'mh:s3'])
    expect(filterUpdates(rows, 'channels')).toEqual([])
  })

  it('counts the series with new chapters, not the chapters or the channels', () => {
    const items = buildUpdates([note(1, 's1', 50), note(2, 's1', 60), note(3, 's2', 70)], all, [follow(1)], display)
    expect(withNewText(items)).toBe(' · 2 with new chapters')
    expect(withNewText(buildUpdates([], all, [follow(1)], display))).toBe('')
  })
})
