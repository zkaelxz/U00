import { describe, expect, it, vi } from 'vitest'

import type { AssStyleOptions } from '../../types/export'
import {
  fileNameHint,
  buildAssRequest,
  buildVideoRequest,
  DEFAULT_VIDEO_CHOICES,
  emptyAssForm,
  formatBytes,
  assFormFromDraft,
  parseSpeakerColors,
  parseVideoChoices,
  parseWrap,
  usableVideoChoices,
  type VideoChoices,
} from './exportForm'

const opts: AssStyleOptions = {
  presets: { Clean: {} },
  default_preset: 'Clean',
  fonts: ['Arial'],
  custom_font_allowed: true,
  alignments: { 'Bottom center': 2 },
  size_range: [10, 100],
  outline_width_range: [0, 8],
  shadow_range: [0, 8],
}

describe('parseSpeakerColors', () => {
  it('parses name = colour rows', () => {
    expect(parseSpeakerColors('A = #FF0000\n\nB=#00ff00').colors).toEqual({ A: '#FF0000', B: '#00ff00' })
  })
  it('rejects a bad row and too many entries', () => {
    expect(parseSpeakerColors('A red').error).toBeTruthy()
    expect(parseSpeakerColors('A = red').error).toBeTruthy()
    const many = Array.from({ length: 201 }, (_, i) => `s${i} = #000000`).join('\n')
    expect(parseSpeakerColors(many).error).toMatch(/200/)
    expect(parseSpeakerColors(`${'x'.repeat(101)} = #000000`).error).toMatch(/100/)
  })
})

describe('parseWrap', () => {
  it('accepts blank and 1..200 only', () => {
    expect(parseWrap('')).toEqual({})
    expect(parseWrap('40')).toEqual({ value: 40 })
    expect(parseWrap('0').error).toBeTruthy()
    expect(parseWrap('201').error).toBeTruthy()
    expect(parseWrap('4.5').error).toBeTruthy()
  })
})

describe('buildAssRequest', () => {
  it('sends only the fields the user set', () => {
    const r = buildAssRequest(emptyAssForm('Clean'), opts)
    expect(r.request).toEqual({
      field: 'en', preset: 'Clean', per_speaker_colors: true, include_notes: false, notes_as_separate_line: false,
    })
  })
  it('sends the reading line and karaoke only with the original text', () => {
    const form = { ...emptyAssForm('Clean'), readingLine: true, karaoke: true }
    expect(buildAssRequest({ ...form, field: 'bilingual' }, opts).request).toMatchObject({ reading_line: true, karaoke: true })
    const english = buildAssRequest(form, opts).request
    expect(english?.reading_line).toBeUndefined()
    expect(english?.karaoke).toBeUndefined()
  })
  it('tidy cue timing is off by default and remembered through the draft', () => {
    expect(emptyAssForm('Clean').tidyTiming).toBe(false)
    const saved = { form: { ...emptyAssForm('Clean'), tidyTiming: true } }
    expect(assFormFromDraft(saved)?.tidyTiming).toBe(true)
    expect(assFormFromDraft({ form: { field: 'en' } })?.tidyTiming).toBe(false)
    expect(emptyAssForm('Clean').speakerNames).toBe(false)
    expect(assFormFromDraft({ form: { speakerNames: true } })?.speakerNames).toBe(true)
  })
  it('sends sound captions only when turned on', () => {
    expect(emptyAssForm('Clean').soundCaptions).toBe(false)
    expect(buildAssRequest({ ...emptyAssForm('Clean'), soundCaptions: true }, opts).request).toMatchObject({ sound_captions: true })
  })
  it('maps overrides', () => {
    const f = { ...emptyAssForm('Clean'), size: '48', bold: 'yes' as const, primary: '#FFFFFF', wrapEn: '30', includeNotes: true, notesAsSeparateLine: true }
    expect(buildAssRequest(f, opts).request).toMatchObject({
      style: { size: 48, bold: true, primary: '#FFFFFF' }, wrap_chars_en: 30, notes_as_separate_line: true,
    })
  })
  it('honours the API ranges and colour format', () => {
    expect(buildAssRequest({ ...emptyAssForm('Clean'), size: '5' }, opts).error).toMatch(/10 to 100/)
    expect(buildAssRequest({ ...emptyAssForm('Clean'), outline: 'red' }, opts).error).toMatch(/#RRGGBB/)
  })
})

describe('Export video choices', () => {
  const kept = (over: Partial<VideoChoices> = {}): VideoChoices => ({ ...DEFAULT_VIDEO_CHOICES, ...over })

  it('start as an MP4 with an English track and no dub', () => {
    expect(usableVideoChoices(kept(), true)).toEqual({
      container: 'mp4', subtitles: 'soft', field: 'en', subtitle_format: 'srt', dub: 'none', default_audio: 'original',
    })
  })

  it('burns in one language: Both falls back to English and is back with a track', () => {
    const both = kept({ field: 'both' })
    expect(usableVideoChoices({ ...both, subtitles: 'burned' }, false).field).toBe('en')
    expect(usableVideoChoices({ ...both, subtitles: 'burned', field: 'zh' }, false).field).toBe('zh')
    expect(usableVideoChoices(both, false).field).toBe('both')
  })

  it('offers ASS only as a track in an MKV', () => {
    const ass = kept({ subtitle_format: 'ass' })
    expect(usableVideoChoices(ass, false).subtitle_format).toBe('srt')
    expect(usableVideoChoices({ ...ass, container: 'mkv' }, false).subtitle_format).toBe('ass')
    expect(usableVideoChoices({ ...ass, container: 'mkv', subtitles: 'burned' }, false).subtitle_format).toBe('srt')
  })

  it('leaves the dub out of a title without one, and which audio plays first unless there are two', () => {
    const dubbed = kept({ dub: 'add', default_audio: 'dub' })
    expect(usableVideoChoices(dubbed, true)).toMatchObject({ dub: 'add', default_audio: 'dub' })
    expect(usableVideoChoices(dubbed, false)).toMatchObject({ dub: 'none', default_audio: 'original' })
    expect(usableVideoChoices({ ...dubbed, dub: 'replace' }, true)).toMatchObject({ dub: 'replace', default_audio: 'original' })
  })

  it('are remembered, except a value that is not an option', () => {
    const all: VideoChoices = { container: 'mkv', subtitles: 'burned', field: 'zh', subtitle_format: 'ass', dub: 'replace', default_audio: 'dub' }
    expect(parseVideoChoices(JSON.parse(JSON.stringify(all)))).toEqual(all)
    expect(parseVideoChoices({ container: 'avi', field: 7, dub: 'add', extra: 'x' })).toEqual(kept({ dub: 'add' }))
    for (const bad of [null, 'mkv', 3]) expect(parseVideoChoices(bad)).toBeNull()
  })
})

describe('buildVideoRequest', () => {
  const style = { ...emptyAssForm('Clean'), size: '48', readingLine: true }
  const ass = (field: 'en' | 'zh' | 'bilingual') => buildAssRequest({ ...style, field }, opts)

  it('sends no ASS style with an SRT track, not even a broken one', () => {
    const broken = vi.fn(() => ({ error: 'Font size must be a whole number from 10 to 100.' }))
    expect(buildVideoRequest(DEFAULT_VIDEO_CHOICES, broken)).toEqual({ request: DEFAULT_VIDEO_CHOICES })
    expect(broken).not.toHaveBeenCalled()
  })

  it('sends the style with burned-in subtitles and with an ASS track', () => {
    const burned: VideoChoices = { ...DEFAULT_VIDEO_CHOICES, subtitles: 'burned' }
    const r = buildVideoRequest(burned, ass).request
    expect(r).toMatchObject({ ...burned, ass: { preset: 'Clean', style: { size: 48 } } })
    expect(r?.ass?.reading_line).toBeUndefined()
    const track: VideoChoices = { ...DEFAULT_VIDEO_CHOICES, container: 'mkv', subtitle_format: 'ass' }
    expect(buildVideoRequest(track, ass).request?.ass).toMatchObject({ style: { size: 48 } })
  })

  it('keeps the reading line when the original text is in it, alone or with English', () => {
    const track: VideoChoices = { ...DEFAULT_VIDEO_CHOICES, container: 'mkv', subtitle_format: 'ass' }
    for (const field of ['zh', 'both'] as const) {
      const r = buildVideoRequest({ ...track, field }, ass).request
      expect(r?.field).toBe(field)
      expect(r?.ass?.reading_line).toBe(true)
    }
  })

  it('says what is wrong with the style instead of sending it', () => {
    const burned: VideoChoices = { ...DEFAULT_VIDEO_CHOICES, subtitles: 'burned' }
    const r = buildVideoRequest(burned, (field) => buildAssRequest({ ...style, field, size: '5' }, opts))
    expect(r).toEqual({ error: 'Font size must be a whole number from 10 to 100.' })
  })
})

describe('formatBytes', () => {
  it('scales units', () => {
    expect(formatBytes(512)).toBe('512 B')
    expect(formatBytes(2048)).toBe('2.0 KB')
    expect(formatBytes(3 * 1024 * 1024)).toBe('3.0 MB')
  })
})

describe('saved Export style', () => {
  it('round-trips per title and ignores bad data', () => {
    expect(assFormFromDraft(null)).toBeNull()
    expect(assFormFromDraft({ fmt: 'srt' })).toBeNull()
    expect(assFormFromDraft({ form: 'nope' })).toBeNull()
    const form = { ...emptyAssForm('Bold'), size: '40' }
    expect(assFormFromDraft({ fmt: 'ass', form: JSON.parse(JSON.stringify(form)) })).toEqual(form)
    expect(assFormFromDraft({ form: { size: 7, preset: 'X', perSpeakerColors: 'yes' } })).toMatchObject({ preset: 'X', size: '', perSpeakerColors: true })
  })
})

describe('fileNameHint', () => {
  it('names the file after the title and language, with a stand-in for a title-less drama', () => {
    expect(fileNameHint('Moon Palace', 'en')).toBe('Moon Palace - subtitles (en)')
    expect(fileNameHint(null, 'bilingual')).toBe('Title - subtitles (bilingual)')
  })
})
