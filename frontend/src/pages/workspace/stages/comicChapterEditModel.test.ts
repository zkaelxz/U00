import { describe, expect, it } from 'vitest'

import { deleteQuestion, moveChapter, sortedByNumber } from './comicChapterEditModel'

const ch = (id: string, title: string, pages = 3) => ({ id, title, pages, chars: null })

describe('comic chapter order', () => {
  it('moves one place and stays put at the ends', () => {
    expect(moveChapter(['a', 'b', 'c'], 1, -1)).toEqual(['b', 'a', 'c'])
    expect(moveChapter(['a', 'b', 'c'], 1, 1)).toEqual(['a', 'c', 'b'])
    expect(moveChapter(['a', 'b'], 0, -1)).toEqual(['a', 'b'])
    expect(moveChapter(['a', 'b'], 1, 1)).toEqual(['a', 'b'])
  })

  it('sorts by the number in the name, keeping ties in order', () => {
    const list = [ch('x', 'Chapter 10'), ch('y', 'Chapter 2'), ch('z', 'Chapter 2 (extra)'), ch('w', 'Chapter 1.5')]
    expect(sortedByNumber(list)).toEqual(['w', 'y', 'z', 'x'])
  })

  it('does not guess when a chapter has no number', () => {
    expect(sortedByNumber([ch('a', 'Chapter 1'), ch('b', 'Epilogue')])).toBeNull()
  })

  it('names the chapter and what goes in the delete question', () => {
    const q = deleteQuestion(ch('a', 'Chapter 4', 1))
    expect(q).toContain('“Chapter 4” (1 page)')
    expect(q).toContain('saved copy')
  })
})
