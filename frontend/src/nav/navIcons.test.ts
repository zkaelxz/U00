import { describe, expect, it } from 'vitest'

import { navIconPath } from './navIcons'

describe('navIconPath', () => {
  it('gives Online its own compass instead of the Library fallback', () => {
    expect(navIconPath('Online')).not.toBe(navIconPath('Library'))
    expect(navIconPath('Online')).toContain('M16.24 7.76')
  })
})
