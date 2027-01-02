import { describe, expect, it } from 'vitest'

import { coverStep } from './coverStep'

describe('coverStep', () => {
  it('keeps asking, with a wait between, until the retries are used up', () => {
    expect(coverStep('/c', 0)).toEqual({ src: '/c' })
    expect(coverStep('/c', 1)).toBe('waiting')
    expect(coverStep('/c', 2)).toEqual({ src: '/c?retry=1' })
    expect(coverStep('/c?a=1', 2)).toEqual({ src: '/c?a=1&retry=1' })
    expect(coverStep('/c', 3)).toBe('waiting')
    expect(coverStep('/c', 24)).toEqual({ src: '/c?retry=12' })
    expect(coverStep('/c', 25)).toBe('waiting')
    expect(coverStep('/c', 26)).toBeNull()
  })

  it('tries the phone route twice, then the PC route until the retries are used up', () => {
    expect(coverStep('/c', 0, '/phone-page/cvx/0')).toEqual({ src: '/phone-page/cvx/0' })
    expect(coverStep('/c', 2, '/phone-page/cvx/0')).toEqual({ src: '/phone-page/cvx/0?retry=1' })
    expect(coverStep('/c', 4, '/phone-page/cvx/0')).toEqual({ src: '/c' })
    expect(coverStep('/c', 6, '/phone-page/cvx/0')).toEqual({ src: '/c?retry=3' })
    expect(coverStep('/c', 26, '/phone-page/cvx/0')).toBeNull()
  })
})
