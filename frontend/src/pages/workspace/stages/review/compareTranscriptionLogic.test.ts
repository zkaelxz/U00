import { describe, expect, it } from 'vitest'

import {
  EMPTY_SELECTION_FORM,
  buildSelection,
  clearedKey,
  compareRunText,
  restoredMode,
  capProblem,
  compareSelectedProblem,
  compareOutcome,
  isSameText,
  promptProblem,
  textDiff,
  translationCost,
  unavailableBackendNotes,
} from './compareTranscriptionLogic'

const form = (over: Partial<typeof EMPTY_SELECTION_FORM>) => ({ ...EMPTY_SELECTION_FORM, ...over })

describe('buildSelection from ticked lines', () => {
  it('sends exactly the ticked ids', () => {
    expect(buildSelection(form({ mode: 'selected' }), [4, 9, 12])).toEqual({
      selection: { kind: 'line_ids', line_ids: [4, 9, 12] },
    })
  })
  it('needs at least one tick and at most the cap', () => {
    expect(buildSelection(form({ mode: 'selected' }), [])).toEqual({ problem: 'Tick at least one line.' })
    const ids = Array.from({ length: 200 }, (_, i) => i + 1)
    expect(buildSelection(form({ mode: 'selected' }), ids)).toHaveProperty('selection')
    const over = buildSelection(form({ mode: 'selected' }), [...ids, 201])
    expect(over).toEqual({ problem: expect.stringContaining('201 lines ticked') })
    expect(over).toEqual({ problem: expect.stringContaining('up to 200') })
  })
  it('follows the server limit when it differs', () => {
    expect(buildSelection(form({ mode: 'selected' }), [1, 2, 3], 2)).toHaveProperty('problem')
  })
  it('other modes ignore the ticks', () => {
    expect(buildSelection(form({ mode: 'flagged' }), [1, 2])).toEqual({ selection: { kind: 'flagged' } })
  })
  it('the bar action is enabled for 1 to 200 ticks only', () => {
    expect(compareSelectedProblem(0)).not.toBeNull()
    expect(compareSelectedProblem(1)).toBeNull()
    expect(compareSelectedProblem(200)).toBeNull()
    expect(compareSelectedProblem(201)).toMatch(/201 lines ticked.*200/)
  })
})

describe('buildSelection', () => {
  it('flagged needs nothing', () => {
    expect(buildSelection(form({ mode: 'flagged' }))).toEqual({ selection: { kind: 'flagged' } })
  })
  it('one line is a range of one', () => {
    expect(buildSelection(form({ mode: 'line', lineNumber: '7' }))).toEqual({
      selection: { kind: 'range', from_number: 7, to_number: 7 },
    })
    expect(buildSelection(form({ mode: 'line', lineNumber: '0' }))).toHaveProperty('problem')
  })
  it('range must be ordered whole numbers', () => {
    expect(buildSelection(form({ mode: 'range', from: '2', to: '9' }))).toEqual({
      selection: { kind: 'range', from_number: 2, to_number: 9 },
    })
    expect(buildSelection(form({ mode: 'range', from: '9', to: '2' }))).toHaveProperty('problem')
    expect(buildSelection(form({ mode: 'range', from: '1.5', to: '3' }))).toHaveProperty('problem')
    expect(buildSelection(form({ mode: 'range', from: '', to: '3' }))).toHaveProperty('problem')
  })
  it('speaker is trimmed and required', () => {
    expect(buildSelection(form({ mode: 'speaker', speaker: ' A ' }))).toEqual({ selection: { kind: 'speaker', speaker: 'A' } })
    expect(buildSelection(form({ mode: 'speaker', speaker: ' ' }))).toHaveProperty('problem')
  })
  it('time needs start before end', () => {
    expect(buildSelection(form({ mode: 'time', startSeconds: '1.5', endSeconds: '30' }))).toEqual({
      selection: { kind: 'time', start_seconds: 1.5, end_seconds: 30 },
    })
    expect(buildSelection(form({ mode: 'time', startSeconds: '5', endSeconds: '5' }))).toHaveProperty('problem')
    expect(buildSelection(form({ mode: 'time', startSeconds: '-1', endSeconds: '5' }))).toHaveProperty('problem')
  })
})

describe('capProblem', () => {
  it('names the count and the limit only when over', () => {
    expect(capProblem(200, 200)).toBeNull()
    expect(capProblem(201, 200)).toContain('201 lines')
    expect(capProblem(201, 200)).toContain('200')
  })
})

describe('promptProblem', () => {
  it('allows up to the server limit of 1000 characters in each field', () => {
    expect(promptProblem('a'.repeat(1000), 'b'.repeat(1000))).toBeNull()
    expect(promptProblem('a'.repeat(1001), '')).toContain('1000')
    expect(promptProblem('', 'b'.repeat(1001))).toContain('1000')
  })
})

describe('textDiff', () => {
  it('marks differing CJK characters on both sides', () => {
    const d = textDiff('魏婴来了', '魏婴来啦')
    expect(d.a.filter((p) => p.changed).map((p) => p.text)).toEqual(['了'])
    expect(d.b.filter((p) => p.changed).map((p) => p.text)).toEqual(['啦'])
    expect(d.a.map((p) => p.text).join('')).toBe('魏婴来了')
  })
  it('marks whole English words', () => {
    const d = textDiff('He is coming now', 'He was coming now')
    expect(d.a.filter((p) => p.changed).map((p) => p.text)).toEqual(['is'])
    expect(d.b.filter((p) => p.changed).map((p) => p.text)).toEqual(['was'])
  })
  it('joins neighbouring changed words across the space between them', () => {
    const d = textDiff('Wei is here', 'Wei has arrived')
    expect(d.a.filter((p) => p.changed).map((p) => p.text)).toEqual(['is here'])
    expect(d.b.filter((p) => p.changed).map((p) => p.text)).toEqual(['has arrived'])
  })
  it('identical text has no change; empty side marks everything', () => {
    expect(textDiff('same', 'same').a.every((p) => !p.changed)).toBe(true)
    expect(textDiff('', 'new').b).toEqual([{ text: 'new', changed: true }])
    expect(textDiff('old', '').a).toEqual([{ text: 'old', changed: true }])
  })
  it('isSameText ignores outer whitespace', () => {
    expect(isSameText(' a ', 'a')).toBe(true)
    expect(isSameText('a', 'b')).toBe(false)
  })
})

describe('compareOutcome', () => {
  it('ready, cancelled and failed', () => {
    expect(compareOutcome({ status: 'done', result: {} })).toEqual({ kind: 'ready' })
    expect(compareOutcome({ status: 'done', result: { failed_reason: 'cancelled' } })).toMatchObject({ kind: 'none' })
    expect(compareOutcome({ status: 'done', result: { failed_reason: 'model_download' } })).toMatchObject({
      text: expect.stringContaining('downloaded'),
    })
    expect(compareOutcome({ status: 'error' })).toMatchObject({ kind: 'none' })
  })
  it("shows the job's own reason instead of the generic line", () => {
    expect(
      compareOutcome({ status: 'error', outcome: 'failed', error: 'ChildFailed: This job took too long and was stopped.' }),
    ).toEqual({ kind: 'none', text: 'This job took too long and was stopped.' })
    expect(
      compareOutcome({
        status: 'done',
        outcome: 'failed',
        outcome_message: 'Qwen3-ASR failed on this audio. qwen-asr is not installed.',
        result: { failed_reason: 'qwen3_asr', detail: 'qwen-asr is not installed.' },
      }),
    ).toEqual({ kind: 'none', text: 'Qwen3-ASR failed on this audio. qwen-asr is not installed.' })
  })
  it('falls back to the fixed line when the reason is unsafe to show', () => {
    expect(compareOutcome({ status: 'error', error: 'OSError: /home/me/model.bin missing' })).toEqual({
      kind: 'none',
      text: 'The comparison failed. Nothing was changed.',
    })
  })
})

describe('returning to a comparison', () => {
  it('restores only a mode that needs no live selection', () => {
    expect(restoredMode('range')).toBe('range')
    expect(restoredMode('selected')).toBe('flagged')
    expect(restoredMode('')).toBe('flagged')
    expect(restoredMode(undefined)).toBe('flagged')
  })

  it('describes the last run', () => {
    expect(compareRunText({ line_count: 183, asr_backend: 'whisper', whisper_size: 'large-v3' }, null)).toBe('Last comparison: 183 lines, whisper · large-v3')
    expect(compareRunText({ line_count: 1, asr_backend: null, whisper_size: null }, null)).toBe('Last comparison: 1 line')
    expect(compareRunText({ line_count: 2, asr_backend: 'whisper', whisper_size: null }, 0)).toMatch(/^Last comparison: .+, 2 lines, whisper$/)
  })

  it('keeps a separate cleared marker per title', () => {
    expect(clearedKey(3)).not.toBe(clearedKey(4))
  })
})

describe('translationCost', () => {
  const est = { free: false, price_unknown: false, estimated_usd: 0.25, effective_cap_usd: null }
  it('names the price, the cap, a free engine and a price that is not known', () => {
    expect(translationCost(est)).toBe(' · translation about $0.25')
    expect(translationCost({ ...est, effective_cap_usd: 2 })).toBe(' · translation about $0.25 (cap $2.00)')
    expect(translationCost({ ...est, free: true, estimated_usd: 0 })).toBe(' · translation is free for this engine')
    expect(translationCost({ ...est, estimated_usd: null, price_unknown: true })).toBe(' · translation price not known')
    expect(translationCost({ ...est, estimated_usd: null })).toBe('')
  })
})

describe('unavailableBackendNotes', () => {
  const backends = [
    { id: 'whisper', label: 'Whisper', available: true, reason: null },
    { id: 'qwen3_asr', label: 'Qwen3 ASR', available: false, reason: 'Needs torch.' },
    { id: 'anime_whisper', label: 'Anime-whisper', available: false, reason: 'Needs a download.' },
  ]
  it('writes out each unavailable backend\'s reason except the chosen one', () => {
    expect(unavailableBackendNotes(backends, 'whisper')).toEqual(['Qwen3 ASR is unavailable: Needs torch.', 'Anime-whisper is unavailable: Needs a download.'])
    expect(unavailableBackendNotes(backends, 'qwen3_asr')).toEqual(['Anime-whisper is unavailable: Needs a download.'])
  })
})
