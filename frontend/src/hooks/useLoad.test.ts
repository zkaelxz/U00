import { describe, expect, it } from 'vitest'

import { settle, type Loaded } from './useLoad'

const first: Loaded<string[]> = { data: null, error: null, stale: false }

describe('settle', () => {
  it('keeps the data and marks it stale when a refetch fails after a success', () => {
    const shown = settle(first, { data: ['a'] })
    const failed = settle(shown, { error: new Error('offline') })
    expect(failed.data).toEqual(['a'])
    expect(failed.stale).toBe(true)
    expect(failed.error).toBeInstanceOf(Error)
  })

  it('leaves a failed first load as an error with no data and not stale', () => {
    const failed = settle(first, { error: new Error('offline') })
    expect(failed).toMatchObject({ data: null, stale: false })
    expect(failed.error).toBeInstanceOf(Error)
  })

  it('clears the error and stale flag when a later load succeeds', () => {
    const failed = settle(settle(first, { data: ['a'] }), { error: new Error('x') })
    expect(settle(failed, { data: ['b'] })).toEqual({ data: ['b'], error: null, stale: false })
  })
})
