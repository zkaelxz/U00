import { describe, expect, it } from 'vitest'

import { applyChapterView, DEFAULT_CHAPTER_VIEW } from './phoneChapters'
import { chaptersBefore, historyRows, type SeriesReads } from './phoneReads'

const chapters = ['a', 'b', 'c', 'd'].map((url) => ({ url }))
const reads: SeriesReads = { read: { a: 1, b: 1 }, last: 'b', lastAt: 5, marked: { c: true } }

describe('applyChapterView', () => {
  it('lists everything by default', () => {
    expect(applyChapterView(chapters, reads, DEFAULT_CHAPTER_VIEW).map((r) => r.index)).toEqual([0, 1, 2, 3])
  })
  it('keeps each chapter\'s place in the full list when filtering', () => {
    expect(applyChapterView(chapters, reads, { ...DEFAULT_CHAPTER_VIEW, onlyUnread: true }).map((r) => r.index)).toEqual([2, 3])
    expect(applyChapterView(chapters, reads, { ...DEFAULT_CHAPTER_VIEW, onlyMarked: true }).map((r) => r.index)).toEqual([2])
  })
  it('turns the order around', () => {
    expect(applyChapterView(chapters, undefined, { ...DEFAULT_CHAPTER_VIEW, flip: true }).map((r) => r.index)).toEqual([3, 2, 1, 0])
  })
})

describe('chaptersBefore', () => {
  it('takes the earlier chapters in reading order', () => {
    expect(chaptersBefore(chapters, 2, 1)).toEqual(['a', 'b'])
    expect(chaptersBefore(chapters, 1, -1)).toEqual(['c', 'd'])
  })
})

describe('historyRows', () => {
  const info = { title: 'T', cover: '', site: { name: 'S', url: 'https://a.example', lang: 'en' }, chapter: 'b' }
  it('lists opened series newest first and skips ones without details', () => {
    const rows = historyRows({ x: { ...reads, lastAt: 1, info }, y: { ...reads, lastAt: 9, info }, z: reads })
    expect(rows.map((r) => r.url)).toEqual(['y', 'x'])
  })
})
