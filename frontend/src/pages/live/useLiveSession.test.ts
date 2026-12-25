import { expect, it } from 'vitest'

import { announceLiveStarted } from '../../api/liveFollows'
import type { LiveSessionSummary } from '../../types/live'
import { sessionOnLoad, sessionOnStarted } from './useLiveSession'

const list = [{ session_id: 'b', status: 'running' }] as unknown as LiveSessionSummary[]

it('opens the session announced before the page mounted, once, then the list\'s pick', () => {
  announceLiveStarted('a')
  expect(sessionOnLoad(list)).toBe('a')
  expect(sessionOnLoad(list)).toBe('b')
})

it('switches to an announced session, but not to the one already shown', () => {
  expect(sessionOnStarted('a', 'b')).toBe('a')
  expect(sessionOnStarted('a', undefined)).toBe('a')
  expect(sessionOnStarted('a', 'a')).toBeNull()
  expect(sessionOnStarted(7, undefined)).toBeNull()
})
