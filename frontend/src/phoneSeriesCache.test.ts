import { describe, expect, it } from 'vitest'

import { KEEP_MS, MAX_SERIES, staleUrls, type CachedSeries } from './phoneSeriesCache'

const entry = (url: string, at: number): CachedSeries => ({ url, at, series: { title: '', cover: '', summary: '', total: 0, chapters: [] } })

describe('staleUrls', () => {
  it('drops entries older than 30 days', () => {
    expect(staleUrls([entry('a', 0), entry('b', KEEP_MS)], KEEP_MS + 1)).toEqual(['a'])
  })
  it('keeps the newest 50', () => {
    const all = Array.from({ length: MAX_SERIES + 2 }, (_, i) => entry(`u${i}`, 1000 + i))
    expect(staleUrls(all, 2000).sort()).toEqual(['u0', 'u1'])
  })
})
