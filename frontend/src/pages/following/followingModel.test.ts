import { describe, expect, it } from 'vitest'

import type { SourceNotification, SourceSummary, TrackedSeries } from '../../types/sources'
import { cardAfter, checkLine, followingRows, followMeta, followStatus, isEnglishSource, placeLabel } from './followingModel'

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
  it('puts every tracked series in one group, whatever its site, and counts only chapters not dismissed', () => {
    const { linked, online } = followingRows(
      [track('eng', 'b'), track('raw', 'x', { title: '' }), track('eng', 'c', { drama_id: 5 })],
      [note('eng', 'b'), note('eng', 'b', true), note('eng', 'c'), note('eng', 'c')],
    )
    expect(linked.map((r) => [r.title, r.unread])).toEqual([['T c', 2]])
    expect(online.map((r) => [r.title, r.unread])).toEqual([['T b', 1], ['x', 0]])
  })
})

describe('followStatus', () => {
  const linked = (extra: Partial<TrackedSeries> = {}) => track('a', 'b', { drama_id: 5, ...extra })

  it("follows the series' own choice, then the global switch", () => {
    expect(followStatus(linked({ auto_import: true }), false).text).toBe('Downloads new chapters')
    expect(followStatus(linked({ auto_import: false }), true).text).toBe('Not downloading')
    expect(followStatus(linked({ auto_import: null }), true).text).toBe('Downloads new chapters')
    expect(followStatus(linked({ auto_import: null }), false).text).toBe('Not downloading')
  })

  it('claims nothing about downloads where the global switch cannot be read, unless the series chose', () => {
    expect(followStatus(linked(), null).text).toBe('Linked to a title')
    expect(followStatus(linked({ auto_import: true }), null).text).toBe('Downloads new chapters')
  })

  it('says when a series is not in the Library, and when it is saved as CBZ', () => {
    expect(followStatus(track('a', 'b'), true).text).toBe('Not in your Library')
    expect(followStatus(track('a', 'b', { save_cbz: true }), true).text).toBe('Not in your Library · Saves CBZ')
  })

  it("puts the site's trouble first", () => {
    expect(followStatus(linked({ auto_import: true, site_trouble: 'silent' }), true)).toEqual({ text: 'Site not answering', warn: true })
    expect(followStatus(linked({ auto_import: true }), true).warn).toBe(false)
  })
})

describe('checkLine', () => {
  const now = 1_000_000_000_000
  const at = now / 1000

  it('says how the last check went and when the next one is', () => {
    expect(checkLine(track('a', 'b'), now)).toBe('Not checked yet')
    expect(checkLine(track('a', 'b', { last_checked: at - 7200, next_check_at: at + 3 * 86400 }), now)).toBe('Checked 2 h ago · next check in 3 d')
    expect(checkLine(track('a', 'b', { last_checked: at - 7200, last_check_error: 'Timed out.' }), now)).toBe('Last check failed: Timed out.')
    expect(checkLine(track('a', 'b', { last_check_error: 'Timed out.', next_check_at: at + 3 * 86400 }), now)).toBe('Last check failed: Timed out · next check in 3 d')
    expect(checkLine(track('a', 'b', { extension_only: true, last_check_error: 'Old error' }), now)).toBe('Extension only: skipped')
  })
})

describe('failing saves on a card', () => {
  it('says when chapters keep failing to save', () => {
    const chapter = { chapter_id: 'c1', title: '', error: '', attempts: 3, last_attempt: null, error_category: null }
    const card = (n: number) => followStatus(track('a', 'b', { save_cbz: true, failing_saves: Array(n).fill(chapter) }), true)
    expect(card(1)).toEqual({ text: '1 chapter keeps failing to save as CBZ', warn: true })
    expect(card(2).text).toBe('2 chapters keep failing to save as CBZ')
    expect(card(0).warn).toBe(false)
  })
})

describe('followMeta', () => {
  it('leaves out the new chapters while they are unknown', () => {
    expect(followMeta(12, 3)).toBe('12 series · 3 with new chapters')
    expect(followMeta(12, null)).toBe('12 series')
  })
})

describe('placeLabel', () => {
  it('names the chapter and page, by its id when the list no longer has it', () => {
    expect(placeLabel({ chapter: 'c2', page: 4 }, [{ id: 'c2', title: 'Chapter 2' }])).toBe('Chapter 2 · page 4')
    expect(placeLabel({ chapter: 'c9', page: 1 }, [{ id: 'c2', title: 'Chapter 2' }])).toBe('c9 · page 1')
  })
})

describe('cardAfter', () => {
  it('is the next card, the one before for the last, and none when nothing is left', () => {
    expect(cardAfter(['a', 'b', 'c'], 'b')).toBe('c')
    expect(cardAfter(['a', 'b', 'c'], 'c')).toBe('b')
    expect(cardAfter(['a'], 'a')).toBeNull()
  })
})
