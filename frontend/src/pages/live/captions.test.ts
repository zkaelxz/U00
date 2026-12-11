import { describe, expect, it } from 'vitest'

import type { LiveCue } from '../../types/live'
import { HOLD_MAX_S, HOLD_MIN_S, HOLD_UNTIL_NEXT_MAX_S, CAPTION_PIECE_CHARS, captionAt, chatDue, pieceAt, splitCaption } from './captions'

const cue = (id: number, start: number, translation: LiveCue['translation'] = 'done', end = start + 2): LiveCue => ({
  id, start, end, text: `src${id}`, translated: translation === 'done' ? `en${id}` : '', translation,
})
// Session timeline 0 is wall-clock 1_000_000 ms; every cue reached the browser 4 s after its speech.
const arrivals = (cues: LiveCue[]) => new Map(cues.map((c) => [c.id, 1_000_000 + c.start * 1000 + 4000]))

describe('captionAt', () => {
  it('shows nothing before any line is known', () => {
    expect(captionAt([], new Map(), 5, 0)).toBeNull()
  })

  it('waits for the delayed picture, not the arrival', () => {
    const cues = [cue(0, 10)]
    const seen = arrivals(cues)
    expect(captionAt(cues, seen, 8, 1_000_000 + 21_000)).toBeNull()
    expect(captionAt(cues, seen, 8, 1_000_000 + 22_500)?.text).toBe('en0')
  })

  it('is never due before the line arrived', () => {
    // The first line reached the browser 1 s after its speech, the second 6 s after.
    const cues = [cue(0, 0), cue(1, 10)]
    const seen = new Map([[0, 1_001_000], [1, 1_016_000]])
    // Line 1 is not drawn early; line 0 stays until it is due.
    expect(captionAt(cues, seen, 0, 1_015_000)?.id).toBe(0)
    expect(captionAt(cues, seen, 0, 1_016_000)?.id).toBe(1)
  })

  it('draws the transcript until the translation is ready', () => {
    const now = 1_000_000 + 14_500
    expect(captionAt([cue(0, 10, 'pending')], arrivals([cue(0, 10)]), 0, now)).toEqual({ id: 0, text: 'src0', pending: true })
    expect(captionAt([cue(0, 10, 'failed')], arrivals([cue(0, 10)]), 0, now)).toMatchObject({ text: 'src0', pending: false })
    expect(captionAt([cue(0, 10, 'cancelled')], arrivals([cue(0, 10)]), 0, now)?.text).toBe('src0')
  })

  it('clears after a few seconds', () => {
    const cues = [cue(0, 10, 'done', 11)]
    const from = 1_000_000 + 14_000
    expect(captionAt(cues, arrivals(cues), 0, from + HOLD_MIN_S * 1000 - 1)).not.toBeNull()
    expect(captionAt(cues, arrivals(cues), 0, from + HOLD_MIN_S * 1000)).toBeNull()
    const long = [cue(0, 10, 'done', 60)]
    expect(captionAt(long, arrivals(long), 0, from + HOLD_MAX_S * 1000)).toBeNull()
  })

  it('keeps a line up until the next one is due, up to a cap', () => {
    // A 20 s gap after a short line: the first stays well past its own hold, but not forever.
    const cues = [cue(0, 10, 'done', 11), cue(1, 40, 'done', 41)]
    const seen = arrivals(cues)
    const from = 1_000_000 + 14_000
    expect(captionAt(cues, seen, 0, from + HOLD_MIN_S * 1000 + 1)?.id).toBe(0)
    expect(captionAt(cues, seen, 0, from + HOLD_UNTIL_NEXT_MAX_S * 1000)).toBeNull()
  })

  it('replaces the line when the next one is due', () => {
    const cues = [cue(0, 10), cue(1, 12)]
    const seen = arrivals(cues)
    expect(captionAt(cues, seen, 0, 1_000_000 + 14_500)?.id).toBe(0)
    expect(captionAt(cues, seen, 0, 1_000_000 + 16_500)?.id).toBe(1)
  })

  it("shows each line of a chunk in turn when the chunk arrives after its lines were due", () => {
    // One 10 s chunk: four lines spoken 2.5 s apart, all reaching the browser at once
    // 13 s after the first; with no picture delay all four are already due.
    const cues = [cue(0, 0), cue(1, 2.5), cue(2, 5), cue(3, 7.5)]
    const seen = new Map(cues.map((c) => [c.id, 1_013_000]))
    const shown = [0, 2500, 5000, 7500].map((ms) => captionAt(cues, seen, 0, 1_013_000 + ms + 100)?.id)
    expect(shown).toEqual([0, 1, 2, 3])
  })

  it('a long feed that arrives at once (a reload) paces only its newest chunk, not the whole history', () => {
    const cues = Array.from({ length: 30 }, (_, i) => cue(i, i * 10))
    const seen = new Map(cues.map((c) => [c.id, 2_000_000]))
    // With a 20 s chunk only the lines after 270 s share the newest chunk: 270 s and before are history.
    expect(captionAt(cues, seen, 0, 2_000_000 + 100, 20)?.id).toBe(28)
    expect(captionAt(cues, seen, 0, 2_000_000 + 10_100, 20)?.id).toBe(29)
  })

  it('a picture delayed enough leaves the timing as it was', () => {
    const cues = [cue(0, 0), cue(1, 2.5)]
    const seen = new Map(cues.map((c) => [c.id, 1_013_000]))
    // Origin 1_013_000 - 2_500; with a 20 s delay line 1 is due at 1_010_500 + 22_500.
    expect(captionAt(cues, seen, 20, 1_033_000 - 100)?.id).toBe(0)
    expect(captionAt(cues, seen, 20, 1_033_000 + 100)?.id).toBe(1)
  })
})

describe('chatDue', () => {
  const msgs = [{ id: 1 }, { id: 2 }, { id: 3 }]
  const seen = new Map([[1, 1000], [2, 5000], [3, 9000]])
  it('holds each message back by the picture delay from when it was first seen', () => {
    expect(chatDue(msgs, seen, 10, 10_999)).toEqual([])
    expect(chatDue(msgs, seen, 10, 11_000)).toEqual([{ id: 1 }])
    expect(chatDue(msgs, seen, 10, 19_000)).toEqual(msgs)
  })
  it('shows everything at once with no delay, and treats a negative delay as none', () => {
    expect(chatDue(msgs, seen, 0, 9000)).toEqual(msgs)
    expect(chatDue(msgs, seen, -5, 9000)).toEqual(msgs)
  })
  it('does not hold back what was there when the panel opened', () => {
    expect(chatDue(msgs, seen, 10, 2000, 2)).toEqual([{ id: 1 }, { id: 2 }])
  })
})

describe('splitCaption and pieceAt', () => {
  const sentence = 'I saw a comment saying that one is stronger.'
  const long = `${sentence} Yeah, yeah, I think so too. We should keep going, because the night is long and the road is longer.`

  it('leaves a short caption whole', () => {
    expect(splitCaption(sentence)).toEqual([sentence])
    expect(pieceAt(sentence, 0.9)).toBe(sentence)
  })

  it('cuts a long caption into pieces that fit, losing no words', () => {
    const pieces = splitCaption(long)
    expect(pieces.length).toBeGreaterThan(1)
    for (const piece of pieces) expect(piece.length).toBeLessThanOrEqual(CAPTION_PIECE_CHARS)
    expect(pieces.join(' ')).toBe(long)
  })

  it('prefers a sentence end to a word boundary', () => {
    expect(splitCaption(long)[0]).toBe(sentence)
  })

  it('cuts text with no spaces at the limit', () => {
    const text = '字'.repeat(CAPTION_PIECE_CHARS * 2 + 5)
    expect(splitCaption(text).map((p) => p.length)).toEqual([CAPTION_PIECE_CHARS, CAPTION_PIECE_CHARS, 5])
  })

  it('steps through the pieces as time passes', () => {
    const pieces = splitCaption(long)
    expect(pieceAt(long, 0)).toBe(pieces[0])
    expect(pieceAt(long, 1)).toBe(pieces[pieces.length - 1])
    expect(pieceAt(long, 0.5)).not.toBe(pieces[0])
  })

  it('shows the first piece when the caption is due and the last just before it clears', () => {
    const cues = [{ ...cue(0, 10), translated: long, translation: 'done' as const }]
    const from = 1_000_000 + 14_000
    expect(captionAt(cues, arrivals(cues), 0, from + 1)?.text).toBe(splitCaption(long)[0])
    expect(captionAt(cues, arrivals(cues), 0, from + HOLD_MIN_S * 1000 - 1)?.text).toBe(splitCaption(long).at(-1))
  })
})
