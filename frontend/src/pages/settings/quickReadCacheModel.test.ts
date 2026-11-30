import { describe, expect, it } from 'vitest'

import { cacheLine } from './quickReadCacheModel'

describe('cacheLine', () => {
  it('names the size, the pages and the oldest age', () => {
    expect(cacheLine({ bytes: 340 * 1024 * 1024, pages: 52, oldest_days: 6 })).toBe('340 MB in 52 pages, the oldest 6 days old.')
  })
  it('says so when nothing is kept', () => {
    expect(cacheLine({ bytes: 0, pages: 0, oldest_days: 0 })).toBe('Nothing kept.')
  })
})
