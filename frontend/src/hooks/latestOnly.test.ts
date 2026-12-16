import { describe, expect, it } from 'vitest'

import { latestOnly } from './latestOnly'

describe('latestOnly', () => {
  it('lets only the newest run apply, whatever order they finish in', () => {
    const guard = latestOnly()
    const first = guard.start()
    const second = guard.start()
    expect(first()).toBe(false)
    expect(second()).toBe(true)
  })

  it('lets a lone run apply', () => {
    expect(latestOnly().start()()).toBe(true)
  })
})
