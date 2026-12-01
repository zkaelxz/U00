import { describe, expect, it } from 'vitest'

import type { ReviewLine, ReviewNote } from '../../types/review'
import { noteOverlayText } from './noteOverlay'

const line = { id: 7, idx: 3 } as ReviewLine
const note = (over: Partial<ReviewNote>): ReviewNote =>
  ({ id: 1, drama_id: 1, line_id: 7, line_idx: 3, term: 'Qijutang', note_type: 'wordplay', note: "lit. 'Hall of Sitting Together'", ...over }) as ReviewNote

describe('noteOverlayText', () => {
  it('joins a line\'s notes the way the ASS export does', () => {
    const text = noteOverlayText([note({}), note({ id: 2, term: 'Dragon', note: 'a pun' })], line)
    expect(text).toBe("Qijutang: lit. 'Hall of Sitting Together'; Dragon: a pun")
  })
  it('ignores other lines and matches by line id before position', () => {
    expect(noteOverlayText([note({ line_id: 8, line_idx: 3 })], line)).toBe('')
    expect(noteOverlayText([note({ line_id: null, line_idx: 3 })], line)).not.toBe('')
  })
  it('is empty with no line or no usable text', () => {
    expect(noteOverlayText([note({})], null)).toBe('')
    expect(noteOverlayText([note({ term: null, note: ' ' })], line)).toBe('')
  })
})
