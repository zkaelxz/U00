import { describe, expect, it } from 'vitest'

import { navIconPath } from './navIcons'

describe('navIconPath', () => {
  it('gives Online its own globe instead of the Library fallback', () => {
    expect(navIconPath('Online')).not.toBe(navIconPath('Library'))
    expect(navIconPath('Online')).toContain('M3 12h18')
  })
})
