import { describe, expect, it } from 'vitest'

import type { SetupReadiness } from '../../../../types/setup'
import { SELECTION_ACTIONS } from './selectionActions'
import { realignStartedText, realignWordsReason } from './useRealignWords'

const ready = { torch: true, torchaudio: true, uroman: true } as SetupReadiness

describe('Re-align words', () => {
  it('is offered in the selection bar', () => {
    expect(SELECTION_ACTIONS.map((a) => a.label)).toContain('Re-align words')
  })

  it('says why it cannot run', () => {
    expect(realignWordsReason(2, false, ready)).toBe('This title has no audio to align against.')
    expect(realignWordsReason(2, true, { ...ready, uroman: false, torchaudio: false })).toBe(
      'Needs torch, torchaudio and uroman (missing: torchaudio, uroman). Install them in Diagnostics.',
    )
    expect(realignWordsReason(0, true, ready)).toBe('Tick at least one line.')
    expect(realignWordsReason(201, true, ready)).toMatch(/^201 lines ticked; re-aligning takes up to 200 at a time/)
  })

  it('runs on up to 200 lines, and while readiness is unknown', () => {
    expect(realignWordsReason(200, true, ready)).toBeNull()
    expect(realignWordsReason(1, true, null)).toBeNull()
  })

  it('names the line count when it starts', () => {
    expect(realignStartedText(1)).toBe('Re-aligning the words of 1 line. Jobs shows the progress.')
    expect(realignStartedText(3)).toBe('Re-aligning the words of 3 lines. Jobs shows the progress.')
  })
})
