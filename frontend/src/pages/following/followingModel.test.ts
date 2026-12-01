import { describe, expect, it } from 'vitest'

import type { SourceNotification, SourceSummary, TrackedSeries } from '../../types/sources'
import { followingRows, isEnglishSource, placeLabel } from './followingModel'

const site = (name: string, languages: string[]) => ({ name, languages }) as unknown as SourceSummary
const track = (source: string, series_id: string, extra: Partial<TrackedSeries> = {}) => ({ source, series_id, title: `T ${series_id}`, url: '', drama_id: null, ...extra }) as TrackedSeries
const note = (source: string, series_id: string, dismissed = false) => ({ id: 1, source, series_id, chapter_id: 'c', created_at: 1, dismissed }) as SourceNotification

describe('isEnglishSource', () => {
  it('is only for a site whose series are all English', () => {
    expect(isEnglishSource(site('a', ['en']))).toBe(true)
    expect(isEnglishSource(site('a', ['en', 'ja']))).toBe(false)
    expect(isEnglishSource(site('a', ['zh']))).toBe(false)
    expect(isEnglishSource(undefined)).toBe(false)
  })
})

describe('followingRows', () => {
  const sources = [site('eng', ['en']), site('raw', ['ja'])]

  it('keeps unlinked follows on English sites and puts the ones with new chapters first', () => {
    const rows = followingRows(
      [track('eng', 'b'), track('eng', 'a'), track('raw', 'x'), track('eng', 'c', { drama_id: 5 })],
      [note('eng', 'b'), note('eng', 'b', true)],
      sources,
    )
    expect(rows.map((r) => r.series_id)).toEqual(['b', 'a'])
    expect(rows[0].unread).toBe(1)
  })
})

describe('placeLabel', () => {
  const list = [{ id: 'c2', title: 'Chapter 2' }]

  it('names the chapter and page, else the new count, else not started', () => {
    expect(placeLabel({ chapter: 'c2', page: 4 }, list, 0)).toBe('Chapter 2 · page 4')
    expect(placeLabel(null, list, 3)).toBe('3 new')
    expect(placeLabel(null, list, 0)).toBe('Not started')
  })
})
