import { describe, expect, it } from 'vitest'

import { ApiError } from '../../api/client'
import {
  startingLink,
  advancedSummary,
  checkOcrImages,
  isDirectAudioUrl,
  isDirectMediaUrl,
  isVideoFile,
  slowUploadHint,
  uploadMinutes,
  RANGES,
  rangeFieldError,
  ocrBackendOptions,
  runOptionProblem,
  runProblemFromError,
  sourceJobIds,
  type AdvancedValues,
} from './sourceForm'

const base: AdvancedValues = {
  beam_size: '5', min_silence_ms: '1000', min_pause_sec: '0.35', vad_threshold: '0.5', hallucination_silence_sec: '0', hardsub_interval_sec: '0.5',
  alignment_method: 'whisper_diff', asr_backend_choice: 'whisper', separation_backend: 'auto',
  separate_vocals_first: false, realign_long_segments: false, whisper_fast_mode: false,
  whisper_repeat_guard: false, split_by_sentences: false, vocabulary_hint: false, use_groq: false, prompt: '',
}

describe('advancedSummary', () => {
  it('says defaults when nothing differs', () => {
    expect(advancedSummary(base)).toBe('defaults')
  })
  it('lists only the values that differ', () => {
    expect(advancedSummary({ ...base, beam_size: '8', use_groq: true, prompt: ' x ' })).toBe('beam 8 · Groq · replacement prompt')
  })
  it('mentions a changed split pause only when it differs from 0.35', () => {
    expect(advancedSummary({ ...base, min_pause_sec: '0.5' })).toBe('split pause 0.5 s')
    expect(advancedSummary({ ...base, difficult_audio: true })).toBe('difficult audio')
    expect(advancedSummary({ ...base, min_pause_sec: '0.350' })).toBe('defaults')
    expect(advancedSummary({ ...base, sensitivity_preset: 'sensitive' })).toBe('more sensitive')
    expect(advancedSummary({ ...base, sensitivity_preset: 'normal' })).toBe('defaults')
  })
  it('mentions the hallucination guard only when it is on', () => {
    expect(advancedSummary({ ...base, hallucination_silence_sec: '3' })).toBe('hallucination guard 3 s')
  })
  it('mentions the name hint only when it is on', () => {
    expect(advancedSummary({ ...base, vocabulary_hint: true })).toBe('name hint')
    expect(advancedSummary(base)).toBe('defaults')
  })
  it('mentions the repeat guard when on, and leaves sentence lines out', () => {
    expect(advancedSummary({ ...base, whisper_repeat_guard: true, split_by_sentences: true }))
      .toBe('repeat guard')
    expect(advancedSummary({ ...base, split_by_sentences: true })).toBe('defaults')
  })
  it('collapses hidden developer knobs into a count when Developer Mode is off', () => {
    const v = { ...base, beam_size: '8', vad_threshold: '0.6', whisper_repeat_guard: true, hardsub_ocr_backend: 'paddle', use_groq: true }
    expect(advancedSummary(v, false)).toBe('Groq · 4 developer options changed')
    expect(advancedSummary({ ...base, separation_backend: 'audio_separator' }, false)).toBe('1 developer option changed')
    expect(advancedSummary({ ...base, hardsub_interval_sec: '2' }, true)).toBe('hardsub every 2 s')
    expect(advancedSummary({ ...base, hardsub_interval_sec: '1' }, true)).toBe('hardsub every 1 s')
    expect(advancedSummary(v, true)).toBe('beam 8 · VAD 0.6 · repeat guard · Groq · hardsub OCR paddle')
  })
  it('does not count knobs at their defaults', () => {
    expect(advancedSummary({ ...base, hardsub_ocr_backend: 'tesseract' }, false)).toBe('defaults')
  })
  it('takes the hardsub OCR default from the language', () => {
    expect(advancedSummary({ ...base, source_language: 'zh', hardsub_ocr_backend: 'auto' }, false)).toBe('defaults')
    expect(advancedSummary({ ...base, source_language: 'zh', hardsub_ocr_backend: 'tesseract' }, false)).toBe('1 developer option changed')
    expect(advancedSummary({ ...base, source_language: 'ja', hardsub_ocr_backend: 'auto' }, false)).toBe('defaults')
    expect(advancedSummary({ ...base, source_language: 'ja', hardsub_ocr_backend: 'tesseract' }, false)).toBe('1 developer option changed')
  })
})

describe('chapter OCR helpers', () => {
  it('offers backends per source language', () => {
    expect(ocrBackendOptions('zh')).toEqual(['tesseract', 'paddle'])
    expect(ocrBackendOptions('ja')).toEqual(['manga_ocr', 'tesseract'])
    expect(ocrBackendOptions('ko')).toEqual(['tesseract'])
    expect(ocrBackendOptions(null)).toEqual(['tesseract', 'paddle'])
    expect(ocrBackendOptions('fr')).toEqual(['tesseract'])
  })
  it('validates image names', () => {
    expect(checkOcrImages([])).toBeNull()
    expect(checkOcrImages(['a.PNG', 'b.jpeg'])).toBeNull()
    expect(checkOcrImages(['a.png', 'b.gif'])).toContain('b.gif')
    expect(checkOcrImages(Array(201).fill('a.png'))).toContain('200')
  })
  it('reattaches to the OCR job', () => {
    expect(sourceJobIds(3)).toContain('ocrchapter_3')
  })
  it('reattaches to a URL download', () => {
    expect(sourceJobIds(3)).toContain('urlmedia_3')
  })
})

describe('runOptionProblem', () => {
  it('flags forced alignment on a Whisper-only title', () => {
    expect(runOptionProblem('whisper', 'qwen3_forced_align')?.field).toBe('alignment_method')
    expect(runOptionProblem('have_transcript', 'qwen3_forced_align')).toBeNull()
  })
  it('has nothing to flag for Whisper-diff on a Whisper-only title', () => {
    expect(runOptionProblem('whisper', 'whisper_diff')).toBeNull()
  })
})

describe('runProblemFromError', () => {
  const err = (code: string, message: string) => new ApiError(422, { code, message })
  it('maps the server sentence to the field it names', () => {
    const msg = "Qwen3 forced alignment needs a transcript to align, but this title is in Whisper-text-only mode."
    expect(runProblemFromError(err('validation_error', msg))).toEqual({ field: 'alignment_method', message: msg })
    expect(runProblemFromError(err('validation_error', 'Use either an exact speaker count or a min/max range, not both.'))?.field).toBe('speakers')
  })
  it('ignores other codes, unknown sentences and path-like text', () => {
    expect(runProblemFromError(err('conflict', 'forced alignment'))).toBeNull()
    expect(runProblemFromError(err('validation_error', 'Invalid transcribe options.'))).toBeNull()
    expect(runProblemFromError(err('validation_error', 'forced alignment failed at /home/me/x'))).toBeNull()
    expect(runProblemFromError(null)).toBeNull()
  })
})

describe('isVideoFile', () => {
  it('tells a video upload from an audio one by extension, any case', () => {
    expect(isVideoFile('Episode 1.WEBM')).toBe(true)
    expect(isVideoFile('clip.mkv')).toBe(true)
    expect(isVideoFile('dub.mp3')).toBe(false)
    expect(isVideoFile('mp4.wav')).toBe(false)
  })
})

describe('isDirectAudioUrl', () => {
  it('reads the extension of the URL path, as the server does', () => {
    expect(isDirectAudioUrl('https://a.example/x/ep.MP3?t=1')).toBe(true)
    expect(isDirectAudioUrl(' https://a.example/x/ep.flac ')).toBe(true)
    expect(isDirectAudioUrl('https://a.example/x/ep.mp4')).toBe(false)
    expect(isDirectAudioUrl('https://a.example/watch?v=x.mp3')).toBe(false)
    expect(isDirectAudioUrl('https://a.example/.mp3')).toBe(false)
    expect(isDirectAudioUrl('not a url')).toBe(false)
  })
})

describe('isDirectMediaUrl', () => {
  it('accepts audio and video file links, not video pages', () => {
    expect(isDirectMediaUrl('https://a.example/x/ep.mp4?t=1')).toBe(true)
    expect(isDirectMediaUrl('https://a.example/x/ep.mp3')).toBe(true)
    expect(isDirectMediaUrl('https://www.youtube.com/watch?v=abc')).toBe(false)
    expect(isDirectMediaUrl('not a url')).toBe(false)
  })
})

describe('rangeFieldError', () => {
  it('flags a Min silence outside the backend range as it is typed', () => {
    expect(rangeFieldError('min_silence_ms', '50')).toBe('Min silence (ms) must be a whole number between 100 and 3000.')
    expect(rangeFieldError('min_silence_ms', '5000')).not.toBeNull()
    expect(rangeFieldError('min_silence_ms', '300')).toBeNull()
    expect(rangeFieldError('min_silence_ms', '')).toBeNull()
  })
  it('uses the plain name for the speech cutoff', () => {
    expect(RANGES.vad_threshold.label).toBe('Quiet-sound cutoff')
    expect(rangeFieldError('vad_threshold', '2')).toContain('Quiet-sound cutoff')
  })
})

describe('slow upload hint', () => {
  it('stays quiet for a small file and warns with minutes for a big one', () => {
    expect(slowUploadHint(100 * 1024 * 1024)).toBeNull()
    expect(uploadMinutes(1024 * 1024 * 1024)).toBe(15)
    expect(slowUploadHint(1024 * 1024 * 1024)).toMatch(/about 15 minutes/)
  })
})

describe('startingLink', () => {
  it('uses a link that names a page, and not one cut to a bare host or /watch', () => {
    expect(startingLink('https://video.example.com/watch?v=abcdefghijk')).toBe('https://video.example.com/watch?v=abcdefghijk')
    expect(startingLink('https://video.example.com/clips/42')).toBe('https://video.example.com/clips/42')
    expect(startingLink('https://video.example.com/watch')).toBe('')
    expect(startingLink('https://video.example.com/')).toBe('')
    expect(startingLink(null)).toBe('')
    expect(startingLink('ftp://x.example.com/a')).toBe('')
  })
})
