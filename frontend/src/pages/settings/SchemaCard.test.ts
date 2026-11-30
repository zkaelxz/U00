import { describe, expect, it } from 'vitest'

import type { SettingsSchemaRow } from '../../types/settings'
import { blockedPhrasesSummary, groupRows, toDraftValue, toSavedValue } from './schemaValues'

const row = (over: Partial<SettingsSchemaRow>): SettingsSchemaRow => ({
  key: 'k', type: 'text', default: null, scope: 'app', label: 'Thing', help: '', unit: '', placeholder: '',
  tab: 'system', section: 'Advanced', custom: false, dev_only: false, choices: null,
  min: null, max: null, max_len: null, multiline: false, ...over,
})

describe('toSavedValue', () => {
  it('floats: blank is the default (null = use .env), 0 is allowed, text and negatives are not', () => {
    const cap = row({ type: 'float', default: null, min: 0, max: 1_000_000 })
    expect(toSavedValue(cap, '')).toEqual({ ok: true, value: null })
    expect(toSavedValue(cap, ' 12.50 ')).toEqual({ ok: true, value: 12.5 })
    expect(toSavedValue(cap, '0')).toEqual({ ok: true, value: 0 })
    for (const bad of ['lots', '-1', '1e3', '2000000']) expect(toSavedValue(cap, bad).ok).toBe(false)
    expect(toSavedValue(cap, 'lots')).toMatchObject({ error: expect.stringContaining('Enter an amount') })
  })

  it('a range below zero takes negative numbers (the Difficult audio confidence floor)', () => {
    const floor = row({ type: 'float', default: -1.5, min: -3, max: -0.5 })
    expect(toSavedValue(floor, ' -1.2 ')).toEqual({ ok: true, value: -1.2 })
    expect(toSavedValue(floor, '-3')).toEqual({ ok: true, value: -3 })
    for (const bad of ['-0.4', '-3.5', '1', '--1', '- 1', '-']) expect(toSavedValue(floor, bad).ok).toBe(false)
  })

  it('ints: whole numbers inside the declared range, blank is the default', () => {
    const upload = row({ type: 'int', default: 20480, min: 100, max: 1_048_576 })
    expect(toSavedValue(upload, '')).toEqual({ ok: true, value: 20480 })
    expect(toSavedValue(upload, ' 4096 ')).toEqual({ ok: true, value: 4096 })
    expect(toSavedValue(upload, '100').ok).toBe(true)
    expect(toSavedValue(upload, '1048576').ok).toBe(true)
    for (const bad of ['99', '0', '-5', '1048577', '1.5', '2 GB', '1e3']) expect(toSavedValue(upload, bad).ok).toBe(false)
    expect(toSavedValue(upload, '1.5')).toMatchObject({ error: 'Enter a whole number from 100 to 1,048,576.' })
  })

  it('choices fall back to the default; paths and text are checked', () => {
    expect(toSavedValue(row({ type: 'choice', default: null }), '')).toEqual({ ok: true, value: null })
    expect(toSavedValue(row({ type: 'choice', default: 'auto' }), 'tesseract')).toEqual({ ok: true, value: 'tesseract' })
    expect(toSavedValue(row({ type: 'path' }), ' C:\\a\\b.exe ')).toEqual({ ok: true, value: 'C:\\a\\b.exe' })
    expect(toSavedValue(row({ type: 'path' }), 'a\nb').ok).toBe(false)
    expect(toSavedValue(row({ type: 'text', max_len: 3 }), 'abcd').ok).toBe(false)
    expect(toSavedValue(row({ type: 'bool' }), true)).toEqual({ ok: true, value: true })
  })
})

describe('reply guard choice', () => {
  const guard = row({ key: 'translate_reply_guard', type: 'choice', default: 'auto', section: 'Translation style',
    choices: ['auto', 'on', 'off'].map((value) => ({ value, label: value })) })

  it('saves each of Auto, On and Off as typed and shows the saved one', () => {
    for (const v of ['auto', 'on', 'off']) {
      expect(toSavedValue(guard, v)).toEqual({ ok: true, value: v })
      expect(toDraftValue(guard, v)).toBe(v)
    }
  })

  it('reads a blank draft as the default, Auto', () => {
    expect(toSavedValue(guard, '')).toEqual({ ok: true, value: 'auto' })
  })
})

describe('toDraftValue', () => {
  it('shows an unset number as blank, and a zero as blank only when the default is 0', () => {
    expect(toDraftValue(row({ type: 'int', default: 0 }), 0)).toBe('')
    expect(toDraftValue(row({ type: 'float' }), null)).toBe('')
    expect(toDraftValue(row({ type: 'int' }), 20480)).toBe('20480')
    expect(toDraftValue(row({ type: 'choice' }), null)).toBe('')
  })

  it('keeps a saved 0 through a save when blank would mean something else', () => {
    const stop = row({ key: 'gpu_guard_stop_minutes', type: 'int', default: 2, min: 0, max: 60 })
    expect(toSavedValue(stop, toDraftValue(stop, 0))).toEqual({ ok: true, value: 0 })
    const cap = row({ key: 'monthly_cap_usd', type: 'float', default: null, min: 0 })
    expect(toSavedValue(cap, toDraftValue(cap, 0))).toEqual({ ok: true, value: 0 })
    expect(toSavedValue(cap, toDraftValue(cap, null))).toEqual({ ok: true, value: null })
  })
})

describe('blockedPhrasesSummary', () => {
  it('counts the non-empty lines', () => {
    expect(blockedPhrasesSummary('')).toBe('Nothing blocked')
    expect(blockedPhrasesSummary(null)).toBe('Nothing blocked')
    expect(blockedPhrasesSummary('please subscribe\n\n  \nthanks for watching\n')).toBe('2 phrases')
    expect(blockedPhrasesSummary('one phrase')).toBe('1 phrase')
  })
})

describe('groupRows', () => {
  const rows = ['a', 'b', 'c', 'd'].map((key) => row({ key }))
  it('puts rows in group order and leaves unnamed rows last, with no heading', () => {
    const out = groupRows(rows, [{ title: 'One', keys: ['c', 'a'] }, { title: 'Two', keys: ['b'] }])
    expect(out.map((g) => [g.title, g.rows.map((r) => r.key)])).toEqual([['One', ['c', 'a']], ['Two', ['b']], [undefined, ['d']]])
  })
  it('drops a group none of whose rows is visible, and keeps one block without groups', () => {
    expect(groupRows(rows, [{ title: 'Gone', keys: ['zzz'] }]).map((g) => g.title)).toEqual([undefined])
    expect(groupRows(rows, undefined)).toEqual([{ rows }])
  })
})
