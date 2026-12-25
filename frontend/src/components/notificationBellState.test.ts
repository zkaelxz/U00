import { describe, expect, it } from 'vitest'

import type { NotificationItem, NotificationTarget } from '../types/notifications'
import {
  LAST_SEEN_KEY,
  NOTHING_SEEN,
  bellLabel,
  isUnread,
  isoTime,
  kindBadge,
  noRowsText,
  readSeen,
  retriedText,
  rowLink,
  seenAfter,
  shortAgo,
  startsAtText,
  targetLink,
  unreadCount,
  writeSeen,
} from './notificationBellState'

const item = (id: number, at: number, kind: NotificationItem['kind'] = 'job_done'): NotificationItem => ({
  id,
  at,
  kind,
  text: `event ${id}`,
  action: null,
  follow_id: null,
  starts_at: null,
  target: null,
  job_id: null,
})

function memoryStorage(): Storage {
  const m = new Map<string, string>()
  return {
    get length() {
      return m.size
    },
    clear: () => m.clear(),
    getItem: (k) => m.get(k) ?? null,
    key: (i) => [...m.keys()][i] ?? null,
    removeItem: (k) => void m.delete(k),
    setItem: (k, v) => void m.set(k, String(v)),
  }
}

function throwingStorage(): Storage {
  const boom = () => {
    throw new Error('blocked')
  }
  return { length: 0, clear: boom, getItem: boom, key: boom, removeItem: boom, setItem: boom }
}

describe('unread count', () => {
  const items = [item(3, 300), item(2, 200), item(1, 100)] // newest first, like the API

  it('counts everything when nothing was seen', () => {
    expect(unreadCount(items, NOTHING_SEEN)).toBe(3)
  })

  it('counts items newer than the last seen one', () => {
    expect(unreadCount(items, { id: 2, at: 200 })).toBe(1)
    expect(unreadCount(items, { id: 3, at: 300 })).toBe(0)
  })

  it('after a server restart (ids start again at 1) newer events still count', () => {
    const seen = { id: 40, at: 1000 }
    const afterRestart = [item(2, 1200), item(1, 1100)]
    expect(unreadCount(afterRestart, seen)).toBe(2)
    expect(isUnread(item(1, 900), seen)).toBe(false)
  })

  it('seeing the list marks its newest id and time; an empty list keeps the mark', () => {
    expect(seenAfter(items, NOTHING_SEEN)).toEqual({ id: 3, at: 300 })
    expect(seenAfter([], { id: 9, at: 9 })).toEqual({ id: 9, at: 9 })
    expect(unreadCount(items, seenAfter(items, NOTHING_SEEN))).toBe(0)
  })
})

describe('last seen in localStorage', () => {
  it('round-trips the mark', () => {
    const store = memoryStorage()
    expect(readSeen(store)).toEqual(NOTHING_SEEN)
    writeSeen({ id: 7, at: 1234.5 }, store)
    expect(store.getItem(LAST_SEEN_KEY)).toBe('{"id":7,"at":1234.5}')
    expect(readSeen(store)).toEqual({ id: 7, at: 1234.5 })
  })

  it('ignores junk and blocked storage', () => {
    const store = memoryStorage()
    store.setItem(LAST_SEEN_KEY, 'not json')
    expect(readSeen(store)).toEqual(NOTHING_SEEN)
    store.setItem(LAST_SEEN_KEY, '{"id":"7","at":null}')
    expect(readSeen(store)).toEqual(NOTHING_SEEN)
    expect(readSeen(throwingStorage())).toEqual(NOTHING_SEEN)
    expect(() => writeSeen({ id: 1, at: 1 }, throwingStorage())).not.toThrow()
    expect(readSeen(null)).toEqual(NOTHING_SEEN)
  })
})

describe('labels', () => {
  it('names the bell with the unread count', () => {
    expect(bellLabel(0)).toBe('Alerts')
    expect(bellLabel(3)).toBe('Alerts, 3 new')
  })

  it('gives each kind a toned, worded badge', () => {
    expect(kindBadge('job_failed')).toEqual({ tone: 'bad', label: 'Failed' })
    expect(kindBadge('job_done')).toEqual({ tone: 'ok', label: 'Done' })
    expect(kindBadge('chapters')).toEqual({ tone: 'info', label: 'New chapters' })
    expect(kindBadge('something_else')).toEqual({ tone: 'neutral', label: 'Update' })
    expect(kindBadge('live')).toEqual({ tone: 'accent', label: 'Live' })
    expect(kindBadge('waiting')).toEqual({ tone: 'warn', label: 'Waiting' })
  })

  it('builds a waiting entry\'s Open link from its target, and none for a target it does not know', () => {
    expect(targetLink({ page: 'glossary', drama_id: 4, series_id: null, follow_id: null })?.href).toBe('#/drama/4/translate?tab=glossary')
    expect(targetLink({ page: 'review', drama_id: 4, series_id: null, follow_id: null })?.href).toBe('#/drama/4/review')
    expect(targetLink({ page: 'series', drama_id: null, series_id: 2, follow_id: null })?.href).toBe('#/series/2')
    expect(targetLink({ page: 'watch', drama_id: 4, series_id: null, follow_id: null })?.href).toBe('#/watch/4')
    expect(targetLink({ page: 'title', drama_id: 4, series_id: null, follow_id: null })?.href).toBe('#/drama/4')
    expect(targetLink({ page: 'jobs', drama_id: null, series_id: null, follow_id: null })?.href).toBe('#/jobs')
    expect(targetLink({ page: 'storage', drama_id: null, series_id: null, follow_id: null })?.href).toBe('#/library-tools?tab=storage')
    expect(targetLink({ page: 'live', drama_id: null, series_id: null, follow_id: 7 })?.href).toBe('#/live?follow=7')
    expect(targetLink({ page: 'live', drama_id: null, series_id: null, follow_id: null })).toBeNull()
    expect(targetLink(null)).toBeNull()
    expect(targetLink(undefined)).toBeNull()
    expect(targetLink({ page: 'glossary', drama_id: null, series_id: 2, follow_id: null })).toBeNull()
    expect(targetLink({ page: 'series', drama_id: 2, series_id: null, follow_id: null })).toBeNull()
    expect(targetLink({ page: 'review', drama_id: 0, series_id: null, follow_id: null })).toBeNull()
    expect(targetLink({ page: 'review', drama_id: 1.5, series_id: null, follow_id: null })).toBeNull()
    expect(targetLink({ page: 'settings', drama_id: 1 } as unknown as NotificationTarget)).toBeNull()
    expect(targetLink({ page: 'jobs', href: 'https://example.com' } as unknown as NotificationTarget)?.href).toBe('#/jobs')
  })

  it('sends a failed job to its own details, and other rows to the place they name', () => {
    const target = { page: 'watch', drama_id: 4, series_id: null, follow_id: null } as const
    const failed = { ...item(1, 1, 'job_failed'), job_id: 'translate_4' }
    expect(rowLink(failed)).toEqual({ href: '#/jobs?job=translate_4', title: 'Open this job on the Jobs page', label: 'See details' })
    expect(rowLink({ ...failed, target })?.href).toBe('#/jobs?job=translate_4')
    expect(rowLink({ ...failed, job_id: null })).toMatchObject({ href: '#/jobs', label: 'Open' })
    // A finished job opens its title; one that finished with errors, or has no title, comes with no target.
    const done = { ...item(1, 1, 'job_done'), job_id: 'translate_4' }
    expect(rowLink({ ...done, target })).toMatchObject({ href: '#/watch/4', label: 'Open' })
    expect(rowLink(done)).toMatchObject({ href: '#/jobs?job=translate_4', label: 'See details' })
    expect(rowLink(item(1, 1, 'chapters'))).toMatchObject({ href: '#/updates', label: 'Open' })
    expect(rowLink(item(1, 1, 'resource'))).toBeNull()
  })

  it('says there is nothing new only once a list has arrived', () => {
    expect(noRowsText(false, false)).toBe('Loading…')
    expect(noRowsText(false, true)).toBe('Could not load alerts.')
    expect(noRowsText(true, false)).toBe('Nothing new. Finished, failed and waiting jobs show up here.')
    expect(noRowsText(true, true)).toBe('Nothing new. Finished, failed and waiting jobs show up here.')
  })

  it('shows a scheduled start in this browser\'s time, and nothing without one', () => {
    expect(startsAtText(1_800_000_000)).toMatch(/^Starts at \d/)
    expect(startsAtText(null)).toBeNull()
    expect(startsAtText(undefined)).toBeNull()
    expect(startsAtText(Number.NaN)).toBeNull()
  })

  it('short relative times', () => {
    const now = 1_000_000
    expect(shortAgo(now - 5, now)).toBe('just now')
    expect(shortAgo(now + 30, now)).toBe('just now') // clock skew never shows "in the future"
    expect(shortAgo(now - 5 * 60, now)).toBe('5 min ago')
    expect(shortAgo(now - 3 * 3600, now)).toBe('3 h ago')
    expect(shortAgo(now - 2 * 86_400, now)).toBe('2 d ago')
    expect(shortAgo(now - 30 * 86_400, now)).not.toMatch(/ago/)
    expect(isoTime(0)).toBe('1970-01-01T00:00:00.000Z')
    expect(isoTime(Number.NaN)).toBeUndefined()
  })
})

describe('Run them again', () => {
  it('says what was put back and what was left for the paid-engine right', () => {
    expect(retriedText({ retried: 3, skipped_paid: 0, skipped_stale: 0, started: true })).toBe('3 items put back in the queue, and the queue started.')
    expect(retriedText({ retried: 1, skipped_paid: 0, skipped_stale: 0, started: false })).toBe('1 item put back in the queue. Start the queue on the Jobs page.')
    expect(retriedText({ retried: 1, skipped_paid: 0, skipped_stale: 1, started: true })).toContain('1 item left as it was: its saved settings no longer apply.')
    expect(retriedText({ retried: 0, skipped_paid: 2, skipped_stale: 0, started: false }))
      .toBe("Nothing was put back in the queue. 2 items left as they were: they may use a paid engine your account can't use.")
  })
})
