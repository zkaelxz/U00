import { describe, expect, it } from 'vitest'

import type { VersionItem } from '../../types/review'
import { costText, lengthText, madeText, metaLine, statusChip, episodeWindow, stripItems, titleHeading, versionsText } from './titleOverviewModel'

const facts = (over: Partial<{ length_seconds: number; owner_name: string | null; private: boolean }> = {}) =>
  ({ length_seconds: 2820, owner_name: null, private: false, ...over })

describe('titleHeading', () => {
  it('puts the episode number before a numbered episode\'s name', () => {
    expect(titleHeading('The Lantern', 3)).toBe('Ep 3 · The Lantern')
    expect(titleHeading('The Lantern', null)).toBe('The Lantern')
    expect(titleHeading('The Lantern', undefined)).toBe('The Lantern')
  })
})

describe('metaLine', () => {
  it('reads episode · length · languages · owner · sharing, as drawn', () => {
    expect(metaLine({ episode: 3, sourceLanguage: 'zh', facts: facts({ owner_name: 'Alex Example' }) }))
      .toBe('Episode 3 · 47 min · Chinese to English · Alex Example\'s · Shared')
  })

  it('says Private for a private title, and no sharing word for a title made at the PC and shared', () => {
    expect(metaLine({ episode: null, sourceLanguage: 'ja', facts: facts({ private: true }) })).toBe('47 min · Japanese to English · Private')
    expect(metaLine({ episode: null, sourceLanguage: 'ja', facts: facts() })).toBe('47 min · Japanese to English')
  })

  it('shows what the title itself says until the facts arrive, and leaves out a length of zero', () => {
    expect(metaLine({ episode: 2, sourceLanguage: 'ko', facts: null })).toBe('Episode 2 · Korean to English')
    expect(metaLine({ episode: null, sourceLanguage: 'en', facts: facts({ length_seconds: 0 }) })).toBe('')
  })
})

describe('lengthText', () => {
  it('rounds to minutes, at least one, and gives hours past an hour', () => {
    expect(lengthText(0)).toBeNull()
    expect(lengthText(20)).toBe('1 min')
    expect(lengthText(2820)).toBe('47 min')
    expect(lengthText(3900)).toBe('1 h 05 min')
  })
})

describe('statusChip', () => {
  it('counts the lines worth a look once every line has English, and nothing otherwise', () => {
    expect(statusChip(9, true)).toBe('9 lines worth a look')
    expect(statusChip(1, true)).toBe('1 line worth a look')
    expect(statusChip(0, true)).toBeNull()
    expect(statusChip(null, true)).toBeNull()
    expect(statusChip(9, false)).toBeNull()
  })
})

describe('costText', () => {
  it('gives the total and the parts that are not zero', () => {
    expect(costText({ total_usd: 0.28, translation_usd: 0.24, checks_usd: 0.04 })).toBe('$0.28 so far (translation $0.24, checks $0.04)')
    expect(costText({ total_usd: 0.3, translation_usd: 0.3, checks_usd: 0 })).toBe('$0.30 so far (translation $0.30)')
    expect(costText({ total_usd: 0.05, translation_usd: 0, checks_usd: 0 })).toBe('$0.05 so far')
    expect(costText({ total_usd: 0.004, translation_usd: 0.004, checks_usd: 0 })).toBe('$0.0040 so far (translation $0.0040)')
  })

  it('says nothing was spent for a title made with free engines', () => {
    expect(costText({ total_usd: 0, translation_usd: 0, checks_usd: 0 })).toBe('Nothing spent so far')
  })
})

describe('madeText', () => {
  const made = { made_at: '2026-12-22T10:00:00', speech_engine: 'faster-whisper', speech_model: 'large-v3', translation_engine: 'claude', translation_model: 'claude-sonnet' }

  it('reads date · speech engine and model · translation engine and model', () => {
    expect(madeText(made)).toBe('22 Dec 2026 · speech (Whisper large-v3) · Claude (claude-sonnet)')
  })

  it('leaves out what is not known, and is null when nothing is', () => {
    expect(madeText({ ...made, translation_engine: null, translation_model: null })).toBe('22 Dec 2026 · speech (Whisper large-v3)')
    expect(madeText({ ...made, speech_engine: null, speech_model: null, translation_model: 'claude' })).toBe('22 Dec 2026 · Claude')
    expect(madeText({ made_at: null, speech_engine: null, speech_model: null, translation_engine: null, translation_model: null })).toBeNull()
  })
})

describe('versionsText', () => {
  const v = (id: number, engine: string, created_at: string, is_active = false, label: string | null = null): VersionItem =>
    ({ id, drama_id: 3, label, engine, model: '', is_active, created_at })

  it('names each saved translation by its label or engine and day, the one in use marked current', () => {
    expect(versionsText([v(2, 'claude', '2026-12-22 10:00:00', true), v(1, 'deepseek', '2026-12-20 09:00:00')]))
      .toBe('Claude 22 Dec 2026 (current) · DeepSeek 20 Dec 2026')
    expect(versionsText([v(4, 'claude', '', false, 'Before the fix')])).toBe('Before the fix')
  })
})

describe('stripItems', () => {
  it('names numbered episodes "Ep N", marks translated ones and gives a running job\'s percent', () => {
    expect(stripItems([
      { id: 1, title: 'One', episode: 2, translated: true },
      { id: 2, title: 'Two', episode: 3, translated: false },
      { id: 3, title: 'Three', episode: 4, translated: false, making: 62 },
      { id: 4, title: 'Bonus', episode: null, translated: false, making: null },
    ])).toEqual([
      { id: 1, name: 'Ep 2', state: '✓' },
      { id: 2, name: 'Ep 3', state: '' },
      { id: 3, name: 'Ep 4', state: 'making 62%' },
      { id: 4, name: 'Bonus', state: 'making' },
    ])
  })
})

describe('episodeWindow', () => {
  const rows = Array.from({ length: 20 }, (_, i) => ({ id: i + 1 }))
  it('shows a short series whole', () => {
    expect(episodeWindow(rows.slice(0, 5), 2)).toEqual({ shown: rows.slice(0, 5), hidden: 0 })
    expect(episodeWindow(rows.slice(0, 8), 2)).toEqual({ shown: rows.slice(0, 8), hidden: 0 })
    expect(episodeWindow(rows.slice(0, 9), 2).hidden).toBe(3)
  })
  it('keeps the open title in view, one before it, and clamps at both ends', () => {
    expect(episodeWindow(rows, 10).shown.map((r) => r.id)).toEqual([9, 10, 11, 12, 13, 14])
    expect(episodeWindow(rows, 1).shown.map((r) => r.id)).toEqual([1, 2, 3, 4, 5, 6])
    expect(episodeWindow(rows, 20).shown.map((r) => r.id)).toEqual([15, 16, 17, 18, 19, 20])
    expect(episodeWindow(rows, 10).hidden).toBe(14)
  })
})
