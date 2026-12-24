import { describe, expect, it } from 'vitest'

import { cleanStartAt, runLine, runSettingsLine, startAtFields, startAtSeconds, whisperNotUsedReason, whisperOnlyControlReason } from './transcribeRun'

const base = { backend: 'whisper', whisperSize: 'large-v3', useGroq: false, useGpu: true, gpuRuntime: 'ok' }

describe('run line', () => {
  it('names the Whisper model and the GPU', () => {
    expect(runLine(base)).toBe('This run will use: Whisper · Whisper large-v3 · GPU on')
    expect(runLine({ ...base, useGpu: false })).toBe('This run will use: Whisper · Whisper large-v3 · GPU off')
  })

  it('says no GPU was found when the setting is on but readiness found none', () => {
    expect(runLine({ ...base, gpuFound: false })).toContain('Whisper large-v3 · GPU on, none found')
    expect(runLine({ ...base, gpuFound: true })).toMatch(/GPU on$/)
    expect(runLine({ ...base, gpuFound: false, useGpu: false })).toMatch(/GPU off$/)
  })

  it('does not claim the GPU when the setting is on but the CUDA runtime is missing', () => {
    expect(runLine({ ...base, gpuRuntime: 'missing' })).toContain('GPU off (CUDA libraries missing, runs on CPU)')
  })

  it('says GPU unknown while the setting has not loaded', () => {
    expect(runLine({ ...base, useGpu: null })).toContain('GPU unknown')
  })

  it('shows the Qwen3 model instead of the Whisper size, and a missing cuBLAS does not change Qwen3', () => {
    const line = runLine({ ...base, backend: 'qwen3_asr_long', gpuRuntime: 'missing' })
    expect(line).toBe('This run will use: Qwen3 ASR on long windows · Qwen3-ASR 1.7B · GPU on')
    expect(line).not.toContain('large-v3')
  })

  it('names both models when Whisper cuts the lines and Qwen3 writes the text', () => {
    expect(runLine({ ...base, backend: 'qwen3_asr' })).toContain('Whisper large-v3 cuts lines, Qwen3-ASR 1.7B writes the text')
  })

  it('names Groq as the cloud run', () => {
    expect(runLine({ ...base, useGroq: true })).toContain('Groq cloud')
  })

  it('describes an aligned transcript, not an ASR backend', () => {
    expect(runLine({ ...base, backend: 'qwen3_asr_long', haveTranscript: true, alignmentMethod: 'whisper_diff' })).toContain('Whisper alignment')
    expect(runLine({ ...base, haveTranscript: true, alignmentMethod: 'qwen3_forced_align' })).toContain('Qwen3 forced aligner')
  })
})

describe('Whisper-only controls', () => {
  it('are off with the reason for the backends that skip Whisper', () => {
    expect(whisperNotUsedReason('qwen3_asr_long')).toBe('Not used with Qwen3 ASR')
    expect(whisperNotUsedReason('qwen3_asr_vad')).toBe('Not used with Qwen3 ASR')
    expect(whisperNotUsedReason('whisper')).toBeNull()
    expect(whisperNotUsedReason('qwen3_asr')).toBeNull()
  })

  it('leave the repeat guard on for anime-whisper, which uses it', () => {
    expect(whisperOnlyControlReason('anime_whisper', 'repeat_guard')).toBeNull()
    expect(whisperOnlyControlReason('anime_whisper', 'fast_mode')).toBe('Not used with Anime-whisper')
    expect(whisperOnlyControlReason('qwen3_asr_long', 'repeat_guard')).toBe('Not used with Qwen3 ASR')
  })
})

describe('start at', () => {
  it('reads seconds, minutes:seconds and hours:minutes:seconds', () => {
    expect(startAtSeconds('90')).toBe(90)
    expect(startAtSeconds('12:30')).toBe(750)
    expect(startAtSeconds('1:02:03')).toBe(3723)
    expect(startAtSeconds('')).toBe(0)
    expect(startAtSeconds('5:')).toBe(300)
    expect(startAtSeconds('999999')).toBe(86400)
  })

  it('keeps only digits and colons', () => {
    expect(cleanStartAt('1 2:3x0')).toBe('12:30')
  })

  it('sends nothing for empty or zero and the seconds otherwise', () => {
    expect(startAtFields('')).toEqual({})
    expect(startAtFields('0:00')).toEqual({})
    expect(startAtFields('2:05')).toEqual({ start_at_seconds: 125 })
  })
})

describe('run settings line speakers', () => {
  const i = { language: 'ja', script: '', voiceDetection: 'auto', beamSize: 5, separateVocals: false, useGroq: false, runDiarize: true, speakers: '2', extraNames: '', promptOverride: '' }

  it('shows a typed count when the model uses it', () => {
    expect(runSettingsLine(i)).toContain('speakers on, 2')
  })

  it('says auto when Nemotron will run and no count is typed', () => {
    expect(runSettingsLine({ ...i, speakers: '', speakerRangeIgnored: true })).toContain('speakers on, auto')
    expect(runSettingsLine({ ...i, speakerRangeIgnored: true })).toContain('speakers on, 2')
  })

  it('stays off when speakers are off', () => {
    expect(runSettingsLine({ ...i, runDiarize: false, speakerRangeIgnored: true })).toContain('speakers off')
  })
})
