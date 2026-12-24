import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { TranslatePresetApplied, TranslateRunConfig, TranslateRunEstimate, WorkflowTierApplied } from '../../types/translateStage'
import {
  memberEngine,
  memberRunForm,
  batchOverride,
  batchSizeRange,
  contextRange,
  applyPresetToForm,
  applyStartToForm,
  skippedNote,
  applyTierToForm,
  buildEstimateParams,
  estimateKeyFor,
  buildPresetBody,
  buildRunBody,
  bulkAvailable,
  bulkReflectAvailable,
  FALLBACK_KIND_MESSAGE,
  failedBatches,
  fallbackKindMismatch,
  fallbackOptions,
  initialForm,
  isTranslationOnly,
  lineRanges,
  loadPresetStart,
  savedRunEstimateParams,
  savedRunForm,
  MAX_FALLBACKS,
  monthSpendText,
  ollamaWarning,
  parseCap,
  reflectAvailable,
  sameEngineKind,
  restoreRunOptions,
  runOptionsDraft,
  splitLines,
  translateButtonLabel,
  styleGuidance,
  validatePresetName,
  TRANSLATION_ONLY,
  validateRun,
  withKeepChecked,
  replaceConfirmText,
  withPresetEngine,
  withSavedEngine,
  defaultBatchSize,
  confirmRunText,
} from './translateForm'

const config = {
  default_style_preset: 'natural',
  style_presets: [{ key: 'natural', label: 'Natural' }, { key: 'wuxia', label: 'Wuxia' }],
  locales: ['en-GB', 'en-US'],
  defaults: { context_window: 5, context_window_ahead: 2, batch_size: 20 },
  translation_engine: 'claude',
  batch_size_defaults: { claude: { '': 60, 'claude-haiku-4-5-20251001': 30 }, gemini: { '': 30 } },
} as unknown as TranslateRunConfig

// No translation-only engine is offered now; the guards still apply to one.
beforeEach(() => {
  TRANSLATION_ONLY.push('fake_mt')
})
afterEach(() => {
  TRANSLATION_ONLY.length = 0
})

describe('batch size default', () => {
  it('follows the engine and model while the field is blank, and a typed value is sent as is', () => {
    const f = initialForm(config)
    expect(defaultBatchSize(config, f)).toBe(60)
    expect(defaultBatchSize(config, { ...f, model: 'claude-haiku-4-5-20251001' })).toBe(30)
    expect(defaultBatchSize(config, { ...f, engine: 'gemini' })).toBe(30)
    expect(defaultBatchSize(config, { ...f, engine: 'unlisted' })).toBe(20)
    expect(validateRun(f, 'claude')).toBeNull()
    expect(buildRunBody(f)).not.toHaveProperty('batch_size')
    expect(buildRunBody({ ...f, batch_size: '25' })).toMatchObject({ batch_size: 25 })
    expect(validateRun({ ...f, batch_size: '91' }, 'claude')).toMatch(/Batch size/)
  })
})

describe('translate form', () => {
  it('starts from the config defaults', () => {
    const f = initialForm(config)
    // A blank batch size means the default for the chosen engine.
    expect(f).toMatchObject({ locale: 'en-US', batch_size: '', context_window: '5', style_preset: 'natural' })
    expect(validateRun(f, 'ollama')).toBeNull()
  })

  it('starts from the Settings default locale and style note when given', () => {
    const f = initialForm({ ...config, default_locale: 'en-GB', default_style_note: 'Terse.' })
    expect(f).toMatchObject({ locale: 'en-GB', style_note: 'Terse.' })
    // An unknown default locale falls back to en-US; a preset's locale still wins.
    expect(initialForm({ ...config, default_locale: 'fr-FR' }).locale).toBe('en-US')
    expect(initialForm({ ...config, default_locale: 'en-GB' }, { locale: 'en-US' }).locale).toBe('en-US')
  })

  it('validates ranges, cap, chain and the force confirmation', () => {
    const base = initialForm(config)
    expect(validateRun({ ...base, batch_size: '0' }, 'x')).toMatch(/Batch size/)
    expect(validateRun({ ...base, batch_size: '201' }, 'x')).toMatch(/Batch size/)
    expect(validateRun({ ...base, context_window: '101' }, 'x')).toMatch(/Context window must/)
    expect(validateRun({ ...base, context_window_ahead: '-1' }, 'x')).toMatch(/ahead/)
    expect(validateRun({ ...base, cost_cap: '-2' }, 'x')).toMatch(/Cost cap/)
    expect(MAX_FALLBACKS).toBe(2)
    expect(validateRun({ ...base, fallbacks: ['a', 'b', 'c'] }, 'x')).toMatch(/At most 2/)
    expect(validateRun({ ...base, fallbacks: ['a', 'b'] }, 'x')).toBeNull()
    expect(validateRun({ ...base, fallbacks: [''] }, 'x')).toMatch(/every fallback/)
    expect(validateRun({ ...base, fallbacks: ['x'] }, 'x')).toMatch(/twice/)
    expect(validateRun({ ...base, engine: 'a', fallbacks: ['b', 'b'] }, 'x')).toMatch(/twice/)
    expect(validateRun({ ...base, force: true }, 'x')).toMatch(/confirmation/)
    expect(validateRun({ ...base, force: true, forceConfirmed: true }, 'x')).toBeNull()
  })

  it('offers only fallback engines of the main engine\'s kind, not already used', () => {
    const all = ['claude', 'gemini', 'openai', 'fake_mt']
    expect(isTranslationOnly('fake_mt')).toBe(true)
    expect(isTranslationOnly('claude')).toBe(false)
    expect(sameEngineKind('claude', 'openai')).toBe(true)
    expect(sameEngineKind('claude', 'fake_mt')).toBe(false)
    // AI main engine: AI engines only, minus the main engine.
    expect(fallbackOptions(all, 'claude', [''], 0)).toEqual(['gemini', 'openai'])
    // A slot never offers an engine chosen in another slot, but keeps its own.
    expect(fallbackOptions(all, 'claude', ['gemini', 'openai'], 1)).toEqual(['openai'])
    expect(fallbackOptions(all, 'claude', ['gemini', 'openai'], 0)).toEqual(['gemini'])
    // Translation-only main engine: translation-only engines only.
    expect(fallbackOptions(all, 'fake_mt', [], -1)).toEqual([])
  })

  it('flags a fallback of a different kind from the main engine', () => {
    const base = initialForm(config)
    expect(fallbackKindMismatch('claude', ['gemini', ''])).toBe(false)
    expect(fallbackKindMismatch('claude', ['fake_mt'])).toBe(true)
    expect(validateRun({ ...base, engine: 'claude', fallbacks: ['gemini'] }, 'x')).toBeNull()
    // The main engine switched kind after the fallback was picked.
    expect(validateRun({ ...base, engine: 'fake_mt', fallbacks: ['gemini'] }, 'x')).toBe(FALLBACK_KIND_MESSAGE)
    // With no engine chosen, the drama's default engine decides the kind.
    expect(validateRun({ ...base, fallbacks: ['fake_mt'] }, 'claude')).toBe(FALLBACK_KIND_MESSAGE)
    // Reflect/Bulk are refused first, with their own reason.
    expect(validateRun({ ...base, engine: 'claude', reflect: true, fallbacks: ['fake_mt'] }, 'x')).toMatch(/normal run/)
  })

  it('builds the run body without line_ids and only sends force when confirmed', () => {
    const base = initialForm(config)
    const body = buildRunBody({ ...base, engine: 'openai', cost_cap: '1.5', fallbacks: ['gemini'], force: true, forceConfirmed: true })
    expect(body).toEqual({
      engine: 'openai',
      style_preset: 'natural',
      style_note: '',
      locale: 'en-US',
      force_retranslate: true,
      context_window: 5,
      context_window_ahead: 2,
      job_cost_cap_usd: 1.5,
      fallback_chain: [{ engine: 'gemini' }],
      default_female_pronouns: false,
      include_genre_notes: true,
    })
    expect('line_ids' in body).toBe(false)
    expect(buildRunBody({ ...base, force: true }).force_retranslate).toBe(false)
  })

  it('asks for approved examples only when the toggle is on, and never keeps it in a draft', () => {
    const f = initialForm(config)
    expect(f.memory_examples).toBe(false)
    expect(buildRunBody(f)).not.toHaveProperty('memory_examples')
    expect(buildRunBody({ ...f, memory_examples: true })).toMatchObject({ memory_examples: true })
    const draft = runOptionsDraft({ form: { ...f, memory_examples: true }, baseEngine: 'claude', reviewFirst: false })
    expect(draft.form).not.toHaveProperty('memory_examples')
  })

  it('parses caps and estimate params', () => {
    expect(parseCap('')).toBeUndefined()
    expect(parseCap('abc')).toBeNull()
    expect(parseCap('0')).toBe(0)
    expect(buildEstimateParams({ ...initialForm(config), cost_cap: 'x' })).toBeNull()
    expect(buildEstimateParams({ ...initialForm(config), engine: 'ollama' })).toMatchObject({ engine: 'ollama', force_retranslate: false })
  })

  it('Keep Checked lines is sent only with a confirmed re-translate, never by the form itself', () => {
    const base = initialForm(config)
    const forced = { ...base, force: true, forceConfirmed: true }
    // The runs that redo picked lines are built from this body and mean to replace Checked lines.
    expect(buildRunBody(forced)).not.toHaveProperty('keep_checked')
    expect(withKeepChecked(buildRunBody(forced), true)).toMatchObject({ force_retranslate: true, keep_checked: true })
    expect(withKeepChecked(buildRunBody(forced), false)).not.toHaveProperty('keep_checked')
    expect(withKeepChecked(buildRunBody({ ...base, force: true }), true)).not.toHaveProperty('keep_checked')
    expect(withKeepChecked(buildRunBody(base), true)).not.toHaveProperty('keep_checked')
    expect(estimateKeyFor(forced, true)).not.toBe(estimateKeyFor(forced, false))
  })

  it('the re-translate confirmation counts the lines it replaces and the Checked ones', () => {
    const c = { translated_count: 10, checked_count: 3 }
    expect(replaceConfirmText(c, true, false)).toBe('I understand this replaces existing English on 7 lines; 3 Checked lines are kept (a snapshot is saved first)')
    expect(replaceConfirmText(c, false, false)).toBe('I understand this replaces existing English on 10 lines, including 3 Checked lines (a snapshot is saved first)')
    expect(replaceConfirmText({ ...c, checked_count: 1 }, true, false)).toContain('; 1 Checked line is kept ')
    expect(replaceConfirmText({ ...c, checked_count: 0 }, true, false)).toBe('I understand this replaces existing English on 10 lines (a snapshot is saved first)')
    // The counts are the whole title's, so a chapter range shows none.
    expect(replaceConfirmText(c, true, true)).toBe('I understand this replaces existing English in the chosen chapters; Checked lines are kept (a snapshot is saved first)')
    expect(replaceConfirmText(c, false, true)).toContain('Checked lines included')
  })

  it('an estimate is only for the engine, model and options it was made with', () => {
    const base = { ...initialForm(config), engine: 'ollama' }
    const key = estimateKeyFor(base)
    expect(key).not.toBeNull()
    expect(estimateKeyFor({ ...base })).toBe(key)
    expect(estimateKeyFor({ ...base, engine: 'claude' })).not.toBe(key)
    expect(estimateKeyFor({ ...base, reflect: true })).not.toBe(key)
    expect(estimateKeyFor({ ...base, cost_cap: 'x' })).toBeNull()
    expect(estimateKeyFor({ ...base, batch_size: '8' })).not.toBe(key)
    expect(estimateKeyFor({ ...base, style_preset: base.style_preset === 'novel' ? 'audio_drama' : 'novel' })).not.toBe(key)
    expect(buildEstimateParams({ ...base, batch_size: '8' })).toMatchObject({ batch_size: 8 })
    expect(buildEstimateParams({ ...base, batch_size: '99999' })?.batch_size).toBeUndefined()
  })

  it('describes month spend without implying a zero cap was reached', () => {
    expect(monthSpendText(1.5, 10)).toBe('Spend this month: $1.50 of $10.00.')
    // No cap set: the API still reports the real month spend.
    expect(monthSpendText(4.25, 0)).toBe('Spent this month: $4.25 (no monthly cap).')
    expect(monthSpendText(4.25, -1)).toBe('Spent this month: $4.25 (no monthly cap).')
  })

  it('splits one-per-line lists', () => {
    expect(splitLines(' a \n\nb\na\n')).toEqual(['a', 'b'])
  })

  it('gates Reflect and bulk by engine and sends the flags', () => {
    const base = initialForm(config)
    const sup = ['claude', 'gemini', 'deepseek']
    expect(reflectAvailable('fake_mt')).toBe(false)
    expect(bulkAvailable('ollama', sup)).toBe(false)
    expect(bulkReflectAvailable('deepseek', sup)).toBe(false)
    expect(validateRun({ ...base, engine: 'fake_mt', reflect: true }, 'x', sup)).toMatch(/Reflect/)
    expect(validateRun({ ...base, engine: 'ollama', bulk: true }, 'x', sup)).toMatch(/Bulk/)
    expect(validateRun({ ...base, engine: 'deepseek', bulk: true, reflect: true }, 'x', sup)).toMatch(/Bulk Reflect/)
    expect(validateRun({ ...base, engine: 'claude', bulk: true, fallbacks: ['gemini'] }, 'x', sup)).toMatch(/Fallback/)
    const ok = { ...base, engine: 'claude', bulk: true, reflect: true }
    expect(validateRun(ok, 'x', sup)).toBeNull()
    expect(buildRunBody(ok)).toMatchObject({ bulk: true, reflect: true })
    expect(buildEstimateParams(ok)).toMatchObject({ bulk: true, reflect: true })
    expect(buildRunBody(base)).not.toHaveProperty('bulk')
  })
})

function memory(): Storage {
  const m = new Map<string, string>()
  return {
    getItem: (k: string) => m.get(k) ?? null,
    setItem: (k: string, v: string) => void m.set(k, v),
    removeItem: (k: string) => void m.delete(k),
  } as Storage
}

describe('preset start values', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('starts the form from the preset style and locale when the server offers them', () => {
    const f = initialForm(config, { style_preset: 'wuxia', locale: 'en-GB' })
    expect(f).toMatchObject({ style_preset: 'wuxia', locale: 'en-GB' })
  })

  it('falls back to the defaults for values the server does not offer', () => {
    const f = initialForm(config, { style_preset: 'gone', locale: 'fr-FR' })
    expect(f).toMatchObject({ style_preset: 'natural', locale: 'en-US' })
  })

  // Nothing writes this key any more (a profile's values are saved on the title); titles
  // created before that still read what the old version kept.
  it('reads the style, locale, toggles and model an older version kept per title', () => {
    const storage = memory()
    vi.stubGlobal('localStorage', storage)
    const keep = (id: number, v: unknown) => storage.setItem(`baihe.translatePreset.${id}`, JSON.stringify(v))
    keep(3, { style_preset: 'wuxia', locale: 'en-GB', other: 'ignored' })
    expect(loadPresetStart(3)).toEqual({ style_preset: 'wuxia', locale: 'en-GB' })
    expect(loadPresetStart(4)).toEqual({})
    keep(7, { default_female_pronouns: true, include_genre_notes: false, engine_model: 'gemini-pro' })
    expect(loadPresetStart(7)).toEqual({
      default_female_pronouns: true, include_genre_notes: false, engine_model: 'gemini-pro',
    })
  })

  it('builds the saved run form from the old preset, then the title start', () => {
    const storage = memory()
    vi.stubGlobal('localStorage', storage)
    storage.setItem('baihe.translatePreset.3', JSON.stringify({ style_preset: 'wuxia' }))
    expect(savedRunForm(config, 3).style_preset).toBe('wuxia')
    expect(savedRunForm(config, 4).style_preset).toBe('natural')
    const started = { ...config, translate_start: { style_preset: 'natural' } } as TranslateRunConfig
    expect(savedRunForm(started, 3).style_preset).toBe('natural')
    expect(savedRunEstimateParams(config, 3, 'claude', '', [4, 5])).toEqual({
      engine: 'claude', force_retranslate: true, style_preset: 'wuxia', line_ids: [4, 5],
    })
    expect(savedRunEstimateParams(config, 4, '', 'm', [])).toEqual({ model: 'm', force_retranslate: true, style_preset: 'natural' })
    const batched = { ...config, translate_start: { batch_size: 12 } } as TranslateRunConfig
    expect(savedRunEstimateParams(batched, 4, '', '', [])).toMatchObject({ batch_size: 12 })
  })

  it('starts the toggles from the preset (defaults: she/her off, genre notes on) and sends them', () => {
    const plain = initialForm(config)
    expect(plain).toMatchObject({ female_pronouns: false, genre_notes: true })
    expect(buildRunBody(plain)).toMatchObject({ default_female_pronouns: false, include_genre_notes: true })
    const f = initialForm(config, { default_female_pronouns: true, include_genre_notes: false })
    expect(f).toMatchObject({ female_pronouns: true, genre_notes: false })
    expect(buildRunBody(f)).toMatchObject({ default_female_pronouns: true, include_genre_notes: false })
  })

  it("starts the toggles from the title's saved choice before a preset or the defaults", () => {
    const saved = { ...config, default_female_pronouns: true, include_genre_notes: false } as TranslateRunConfig
    expect(initialForm(saved)).toMatchObject({ female_pronouns: true, genre_notes: false })
    expect(initialForm(saved, { default_female_pronouns: false, include_genre_notes: true })).toMatchObject({
      female_pronouns: true,
      genre_notes: false,
    })
    const half = { ...config, default_female_pronouns: false, include_genre_notes: null } as TranslateRunConfig
    expect(initialForm(half, { default_female_pronouns: true, include_genre_notes: false })).toMatchObject({
      female_pronouns: false,
      genre_notes: false,
    })
  })

  it('prefills the preset model only when the title engine offers it', () => {
    const withEngines = {
      ...config,
      translation_engine: 'gemini',
      engines: [{ name: 'gemini', models: ['gemini-flash', 'gemini-pro'] }, { name: 'claude', models: ['c1'] }],
    } as unknown as TranslateRunConfig
    const f = initialForm(withEngines, { engine_model: 'gemini-pro' })
    expect(f).toMatchObject({ engine: '', model: 'gemini-pro' })
    expect(buildRunBody(f)).toMatchObject({ model: 'gemini-pro' })
    expect(buildEstimateParams(f)).toMatchObject({ model: 'gemini-pro' })
    expect(initialForm(withEngines, { engine_model: 'c1' }).model).toBe('')
    expect(initialForm({ ...withEngines, translation_engine: 'claude' }, { engine_model: 'gemini-pro' }).model).toBe('')
    expect(initialForm(config, { engine_model: 'gemini-pro' }).model).toBe('')
  })

  it('ignores corrupt data and survives throwing storage', () => {
    vi.stubGlobal('localStorage', { getItem: () => '{"style_preset":5,"locale":"en-GB"}' })
    expect(loadPresetStart(1)).toEqual({ locale: 'en-GB' })
    const boom = () => {
      throw new Error('blocked')
    }
    vi.stubGlobal('localStorage', { getItem: boom, setItem: boom, removeItem: boom })
    expect(loadPresetStart(1)).toEqual({})
  })
})

describe('workflow tiers (X02) and save as preset (X22)', () => {
  const withEngines = {
    ...config,
    translation_engine: 'fake_mt',
    engines: [
      { name: 'claude', models: ['claude-sonnet-5-5', 'claude-opus-5-5'] },
      { name: 'deepseek', models: null },
      { name: 'fake_mt', models: null },
    ],
    bulk_supported_engines: ['claude', 'deepseek'],
  } as unknown as TranslateRunConfig
  const release: WorkflowTierApplied = {
    drama_id: 1, tier: 'release', label: 'Release', translation_engine: 'claude',
    engine_model: 'claude-opus-5-5', reflect: true, auto_qc: true,
  }
  const draft: WorkflowTierApplied = {
    drama_id: 1, tier: 'draft', label: 'Draft', translation_engine: 'deepseek',
    engine_model: null, reflect: false, auto_qc: false,
  }

  it('fills engine and model, keeps Reflect off and leaves the rest alone', () => {
    const base = { ...initialForm(withEngines), style_note: 'keep', locale: 'en-GB', genre_notes: false }
    const f = applyTierToForm(base, release, withEngines)
    expect(f).toMatchObject({ engine: 'claude', model: 'claude-opus-5-5', reflect: false })
    expect(f).toMatchObject({ style_note: 'keep', locale: 'en-GB', genre_notes: false, force: false })
    const d = applyTierToForm(f, draft, withEngines)
    expect(d).toMatchObject({ engine: 'deepseek', model: '', reflect: false })
  })

  it('drops an unlisted model and a bulk choice that no longer fits', () => {
    const noOpus = { ...withEngines, engines: [{ name: 'claude', models: ['claude-sonnet-5-5'] }] } as unknown as TranslateRunConfig
    expect(applyTierToForm(initialForm(noOpus), release, noOpus).model).toBe('')
    const bulky = { ...initialForm(withEngines), engine: 'claude', bulk: true }
    // Release: Reflect + bulk needs a batch API; claude has one.
    expect(applyTierToForm(bulky, release, withEngines).bulk).toBe(true)
    // Draft on DeepSeek: plain bulk (off-peak) still fits.
    expect(applyTierToForm(bulky, draft, withEngines).bulk).toBe(true)
    const noBulk = { ...withEngines, bulk_supported_engines: [] } as unknown as TranslateRunConfig
    expect(applyTierToForm(bulky, release, noBulk).bulk).toBe(false)
  })

  it('after a tier, Default means the new engine for validation and presets', () => {
    // The drama was on fake_mt (translation-only); Release saves claude.
    const c = withSavedEngine(withEngines, release)
    expect(c.translation_engine).toBe('claude')
    expect(withSavedEngine(c, release)).toBe(c)
    const f = { ...applyTierToForm(initialForm(withEngines), release, withEngines), engine: '', model: '' }
    expect(validateRun(f, c.translation_engine)).toBeNull()
    expect(buildPresetBody(f, c.translation_engine, 'Mine').translation_engine).toBe('claude')
    expect(buildRunBody(f).engine).toBeUndefined()   // server uses the drama's (new) engine
  })

  it('validates the preset name', () => {
    expect(validatePresetName('   ')).toMatch(/name/)
    expect(validatePresetName('x'.repeat(101))).toMatch(/100/)
    expect(validatePresetName(' Mine ')).toBeNull()
  })

  it('builds the preset body from the form', () => {
    const f = { ...initialForm(withEngines), style_preset: 'wuxia', locale: 'en-GB', female_pronouns: true, genre_notes: false }
    // The English variant is never saved: a profile does not carry it.
    expect(buildPresetBody(f, 'fake_mt', ' Mine ')).toEqual({
      name: 'Mine', translation_engine: 'fake_mt', engine_model: null, style_preset: 'wuxia',
      locale: null, default_female_pronouns: true, include_genre_notes: false,
      options: { reflect: false, bulk: false, context_window: 5, context_window_ahead: 2 },
    })
    const g = { ...f, engine: 'claude', model: 'claude-sonnet-5' }
    expect(buildPresetBody(g, 'fake_mt', 'Mine', true)).toMatchObject({
      translation_engine: 'claude', engine_model: 'claude-sonnet-5', overwrite: true,
    })
  })
})

describe('apply a saved preset (parity X03/X04)', () => {
  const c = {
    ...config,
    translation_engine: 'fake_mt',
    style_presets: [{ key: 'natural', label: 'Natural', guidance: 'Sound natural.' }, { key: 'wuxia', label: 'Wuxia' }],
    engines: [
      { name: 'claude', models: ['claude-a', 'claude-b'] },
      { name: 'fake_mt', models: [] },
    ],
    bulk_supported_engines: ['claude'],
  } as unknown as TranslateRunConfig
  const preset = (o: Partial<TranslatePresetApplied> = {}): TranslatePresetApplied => ({
    drama_id: 1, preset_id: 2, name: 'Mine', translation_engine: 'claude', engine_model: 'claude-b',
    style_preset: 'wuxia', locale: 'en-GB', default_female_pronouns: true, include_genre_notes: false, ...o,
  })

  it('fills engine, model, style, locale and toggles', () => {
    const f = applyPresetToForm(initialForm(c), preset(), c)
    expect(f).toMatchObject({
      engine: 'claude', model: 'claude-b', style_preset: 'wuxia', locale: 'en-GB',
      female_pronouns: true, genre_notes: false,
    })
  })

  it('skips values the server no longer offers and keeps the engine when the preset has none', () => {
    const base = { ...initialForm(c), model: 'kept' }
    const f = applyPresetToForm(base, preset({ translation_engine: null, engine_model: null, style_preset: 'gone', locale: 'xx' }), c)
    expect(f).toMatchObject({ engine: '', model: 'kept', style_preset: 'natural', locale: 'en-US' })
    const g = applyPresetToForm(initialForm(c), preset({ engine_model: 'claude-z' }), c)
    expect(g.model).toBe('')
  })

  it('drops Reflect/Bulk that the new engine cannot run', () => {
    const base = { ...initialForm(c), engine: 'claude', reflect: true, bulk: true }
    const f = applyPresetToForm(base, preset({ translation_engine: 'fake_mt', engine_model: null }), c)
    expect(f).toMatchObject({ engine: 'fake_mt', reflect: false, bulk: false })
  })

  it('moves the config default engine only when the preset has one', () => {
    expect(withPresetEngine(c, preset()).translation_engine).toBe('claude')
    expect(withPresetEngine(c, preset({ translation_engine: null }))).toBe(c)
  })

  it('reads the style guidance text', () => {
    expect(styleGuidance(c, 'natural')).toBe('Sound natural.')
    expect(styleGuidance(c, 'wuxia')).toBe('')
  })
})

describe('failed batches notice (X01)', () => {
  it('summarises batches, 1-based lines and distinct reasons', () => {
    const r = failedBatches([
      { batch_index: 0, lines: [0, 1, 2], error: 'timeout' },
      { batch_index: 3, lines: [8, 2], error: 'timeout' },
      { batch_index: 4, lines: [11], error: 'blocked' },
    ])
    expect(r).toEqual({ batches: 3, lineNumbers: [1, 2, 3, 9, 12], reasons: ['timeout', 'blocked'] })
    expect(lineRanges(r!.lineNumbers)).toBe('1-3, 9, 12')
  })
  it('is null for nothing and tolerates a malformed record', () => {
    expect(failedBatches(null)).toBeNull()
    expect(failedBatches([])).toBeNull()
    expect(failedBatches({ lines: [1] })).toBeNull()
    expect(failedBatches([null, 'x', { lines: ['a', -1, 1.5, 4] }])).toEqual({ batches: 3, lineNumbers: [5], reasons: [] })
    expect(lineRanges([])).toBe('')
  })
})

describe('Ollama reachability warning (X24)', () => {
  it('warns only when the engine in use is Ollama and the server got no answer', () => {
    expect(ollamaWarning('ollama', false)).toBe(true)
    expect(ollamaWarning('ollama', true)).toBe(false)
  })

  it('stays quiet when reachability was not checked (saved engine is not Ollama)', () => {
    expect(ollamaWarning('ollama', null)).toBe(false)
    expect(ollamaWarning('ollama', undefined)).toBe(false)
  })

  it('stays quiet for other engines, even with a stale false', () => {
    expect(ollamaWarning('claude', false)).toBe(false)
    expect(ollamaWarning('', false)).toBe(false)
  })
})

describe('remembered run options', () => {
  // The per-drama draft store (hooks/useStageDraft) as the Translate stage sees it.
  let drafts: Record<number, Record<string, unknown>> = {}
  const cfg = {
    ...config,
    translation_engine: 'deepseek',
    bulk_supported_engines: ['claude'],
    engines: [{ name: 'deepseek', models: ['d1'] }, { name: 'claude', models: ['c1', 'c2'] }],
  } as unknown as TranslateRunConfig
  const save = (id: number, patch: object, extra: object = {}, engineDefault?: number) => {
    const out = runOptionsDraft({ form: { ...initialForm(cfg), ...patch }, baseEngine: 'deepseek', reviewFirst: false, ...extra }, engineDefault)
    drafts[id] = JSON.parse(JSON.stringify(out)) as Record<string, unknown>
  }
  const restore = (id: number, c = cfg) => restoreRunOptions(drafts[id] ?? null, initialForm(c), c)

  beforeEach(() => {
    drafts = {}
  })

  it('saves and restores the choices, including the glossary toggle', () => {
    save(1, {
      engine: 'claude', model: 'c2', style_preset: 'wuxia', locale: 'en-GB', style_note: 'keep puns',
      batch_size: '30', context_window: '7', context_window_ahead: '3', cost_cap: '1.5',
    }, { reviewFirst: true })
    const r = restore(1)
    expect(r.form).toMatchObject({
      engine: 'claude', model: 'c2', style_preset: 'wuxia', locale: 'en-GB', style_note: 'keep puns',
      batch_size: '30', context_window: '7', context_window_ahead: '3', cost_cap: '1.5',
    })
    expect(r.reviewFirst).toBe(true)
  })

  it('never restores a pending re-translate or stores anything but plain choices', () => {
    save(1, { force: true, forceConfirmed: true })
    expect(restore(1).form).toMatchObject({ force: false, forceConfirmed: false })
    const raw = JSON.stringify(drafts)
    expect(raw).not.toMatch(/key|secret|force|pronouns|genre/i)
  })

  it('falls back to the defaults for values that are no longer valid', () => {
    save(1, {
      engine: 'gone', style_preset: 'gone', locale: 'fr-FR', batch_size: 'abc', cost_cap: '-3',
    })
    expect(restore(1).form).toEqual(initialForm(cfg))
    save(2, { engine: 'claude', model: 'nope', fallbacks: ['claude', 'ghost'] })
    expect(restore(2).form).toMatchObject({ engine: 'claude', model: '', fallbacks: [] })
    save(3, { reflect: true, bulk: true, engine: 'claude' })
    expect(restore(3).form).toMatchObject({ reflect: false, bulk: true })
  })

  it('keeps a batch size the person typed that differs from the default', () => {
    save(1, { engine: 'claude', batch_size: '30' })
    expect(restore(1).form.batch_size).toBe('30')
  })

  it('drops a batch size saved by an older version that was the default then', () => {
    save(1, { engine: 'claude', batch_size: '30' })
    const old = { ...drafts[1] } as Record<string, unknown>
    delete old.v
    drafts[1] = old
    expect(restore(1).form.batch_size).toBe('')
  })

  it('stores a batch size typed equal to the engine default as blank', () => {
    save(1, { engine: 'claude', batch_size: '60' }, {}, 60)
    expect((drafts[1].form as Record<string, unknown>).batch_size).toBe('')
    expect(restore(1).form.batch_size).toBe('')
  })

  it('drops a restored batch size that equals the default today', () => {
    save(1, { engine: 'claude', batch_size: '60' })
    expect(restore(1).form.batch_size).toBe('')
  })

  it('clamps numbers to the field range', () => {
    save(1, { batch_size: '500', context_window: '0', context_window_ahead: '101' })
    expect(restore(1).form).toMatchObject({ batch_size: '90', context_window: '0', context_window_ahead: '100' })
  })

  it("lets the title's saved engine win when it changed since", () => {
    save(1, { engine: 'claude', model: 'c1', style_preset: 'wuxia' })
    const moved = { ...cfg, translation_engine: 'claude' } as TranslateRunConfig
    expect(restore(1, moved).form).toMatchObject({ engine: '', model: '', style_preset: 'wuxia' })
  })

  it('keeps each title separate', () => {
    save(1, { style_preset: 'wuxia' })
    save(2, { locale: 'en-GB' })
    expect(restore(1).form).toMatchObject({ style_preset: 'wuxia', locale: 'en-US' })
    expect(restore(2).form).toMatchObject({ style_preset: 'natural', locale: 'en-GB' })
    expect(restore(3).form).toEqual(initialForm(cfg))
  })

  it('ignores a draft without a form or with the wrong shapes', () => {
    expect(restoreRunOptions(null, initialForm(cfg), cfg).form).toEqual(initialForm(cfg))
    expect(restoreRunOptions({ reviewFirst: true }, initialForm(cfg), cfg)).toEqual({ form: initialForm(cfg), reviewFirst: false })
    expect(restoreRunOptions({ form: 'nope', reviewFirst: 'yes' }, initialForm(cfg), cfg)).toEqual({ form: initialForm(cfg), reviewFirst: false })
  })
})

describe('batch size override', () => {
  const f = initialForm(config)
  it('is null while blank or equal to the engine default', () => {
    expect(batchOverride(config, f)).toBeNull()
    expect(batchOverride(config, { ...f, batch_size: '60' })).toBeNull()
  })
  it('names the typed value and the engine default', () => {
    expect(batchOverride(config, { ...f, batch_size: ' 30 ' })).toEqual({ value: '30', engineDefault: 60 })
  })
  it('follows the chosen model\'s default', () => {
    expect(batchOverride(config, { ...f, model: 'claude-haiku-4-5-20251001', batch_size: '30' })).toBeNull()
  })
})

describe('range hints', () => {
  it('reads the limits from the constants', () => {
    expect(batchSizeRange()).toBe('1-90 lines')
    expect(contextRange()).toBe('0-100 lines')
    expect(validateRun({ ...initialForm(config), batch_size: '91' }, 'claude')).toBe('Batch size must be a whole number, 1-90 lines.')
  })
})

describe('translate button label', () => {
  it('says what the button does', () => {
    expect(translateButtonLabel(false, 1)).toBe('Translate 1 line')
    expect(translateButtonLabel(false, 4)).toBe('Translate 4 lines')
    expect(translateButtonLabel(true, 4)).toBe('Scan glossary, then translate')
  })
})

describe('a profile left on the title (applyStartToForm)', () => {
  const c = {
    ...config,
    translation_engine: 'claude',
    style_presets: [{ key: 'natural', label: 'Natural' }, { key: 'wuxia', label: 'Wuxia' }],
    engines: [{ name: 'claude', models: ['claude-a', 'claude-b'] }, { name: 'deepseek', models: [] }, { name: 'gemini', models: [] }],
    bulk_supported_engines: ['claude'],
  } as unknown as TranslateRunConfig

  it('fills every run option the profile holds', () => {
    const f = applyStartToForm(initialForm(c), {
      style_preset: 'wuxia', engine_model: 'claude-b', style_note: 'Keep honorifics.', batch_size: 12,
      context_window: 4, context_window_ahead: 1, cost_cap: 1.5, fallback_engines: ['deepseek'],
    }, c)
    expect(f).toMatchObject({
      style_preset: 'wuxia', model: 'claude-b', style_note: 'Keep honorifics.', batch_size: '12',
      context_window: '4', context_window_ahead: '1', cost_cap: '1.5', fallbacks: ['deepseek'],
    })
  })

  it('is a no-op without a profile and never touches the English variant', () => {
    const base = { ...initialForm(c), locale: 'en-GB' }
    expect(applyStartToForm(base, undefined, c)).toBe(base)
    expect(applyStartToForm(base, {}, c).locale).toBe('en-GB')
  })

  it('starts from the English variant the last run used, when this server still offers it', () => {
    const base = { ...initialForm(c), locale: 'en-US' }
    expect(applyStartToForm(base, { locale: 'en-GB' }, c).locale).toBe('en-GB')
    expect(applyStartToForm(base, { locale: 'xx-XX' }, c).locale).toBe('en-US')
  })

  it('skips what this server or engine does not offer', () => {
    const f = applyStartToForm(initialForm(c), {
      style_preset: 'gone', engine_model: 'claude-z', batch_size: 999, fallback_engines: ['nope', 'claude'],
    }, c)
    expect(f).toMatchObject({ style_preset: 'natural', model: '', batch_size: '90', fallbacks: [] })
  })

  it('keeps Reflect only where it can run, and bulk only where it is supported', () => {
    const noReflect = { ...c, translation_engine: 'fake_mt' } as unknown as TranslateRunConfig
    expect(applyStartToForm(initialForm(noReflect), { reflect: true }, noReflect).reflect).toBe(false)
    expect(applyStartToForm(initialForm(c), { bulk: true }, c).bulk).toBe(true)
    const deepseek = { ...c, translation_engine: 'deepseek' } as unknown as TranslateRunConfig
    expect(applyStartToForm(initialForm(deepseek), { bulk: true }, deepseek).bulk).toBe(false)
  })

  it('an applied profile carries its options into the form', () => {
    const p = {
      drama_id: 1, preset_id: 2, name: 'Mine', translation_engine: 'claude', engine_model: null,
      style_preset: null, locale: null, default_female_pronouns: false, include_genre_notes: true,
      options: { batch_size: 8 }, skipped: ['beam_size'],
    } as TranslatePresetApplied
    expect(applyPresetToForm(initialForm(c), p, c).batch_size).toBe('8')
  })

  it("an older preset's toggles start the form only while the title has no saved choice", () => {
    const start = { default_female_pronouns: true, include_genre_notes: false }
    expect(applyStartToForm(initialForm(c), start, c)).toMatchObject({ female_pronouns: true, genre_notes: false })
    const saved = { ...c, default_female_pronouns: false, include_genre_notes: true } as unknown as TranslateRunConfig
    expect(applyStartToForm(initialForm(saved), start, saved)).toMatchObject({ female_pronouns: false, genre_notes: true })
  })

  it('names what was left out for the title language', () => {
    expect(skippedNote(['asr_backend_choice', 'whisper_size'])).toMatch(/asr backend choice, whisper size/)
    expect(skippedNote([])).toBe('')
    expect(skippedNote(undefined)).toBe('')
  })
})

describe('Save as profile captures every form field', () => {
  it('saves run options, and leaves blank ones out', () => {
    const f = {
      ...initialForm(config), style_note: ' Be formal ', batch_size: '15', cost_cap: '2', reflect: true,
      fallbacks: ['deepseek'],
    }
    const body = buildPresetBody(f, 'claude', 'P')
    expect(body.locale).toBeNull()
    expect(body.options).toEqual({
      reflect: true, bulk: false, style_note: 'Be formal', batch_size: 15,
      context_window: 5, context_window_ahead: 2, cost_cap: 2, fallback_engines: ['deepseek'],
    })
  })
})

describe('a member\'s run', () => {
  it('sends no engine, model, fallback, Bulk or Reflect', () => {
    const f = { ...initialForm(config), engine: 'claude', model: 'm', fallbacks: ['deepseek'], bulk: true, reflect: true }
    expect(memberRunForm(f)).toMatchObject({ engine: '', model: '', fallbacks: [], bulk: false, reflect: false })
  })
  it('runs the default when the account may use it, else Ollama', () => {
    const engines = [{ name: 'claude', free: false }, { name: 'ollama', free: false }]
    expect(memberEngine('claude', engines, false)).toBe('ollama')
    expect(memberEngine('claude', engines, true)).toBe('claude')
    expect(memberEngine('ollama', engines, false)).toBe('ollama')
  })
})

describe('confirmRunText', () => {
  const est = (over: Partial<TranslateRunEstimate>): TranslateRunEstimate => ({
    engine: 'claude', model: null, estimated_usd: 1.0, alignment_check_usd: 0.1, target_line_count: 480, free: false,
    cap_applies: true, effective_cap_usd: 60, monthly_refusal: false, estimate_above_cap: false,
    balance_too_low: false, price_unknown: false, confirm_above_usd: 0.5, ...over,
  })

  it('asks when the run may cost more than the amount, judge and a quarter\'s margin included', () => {
    expect(confirmRunText(est({}), 0.5)).toBe(
      'This run may cost up to $1.38 (likely about $1.10). Runs that may cost more than $0.50 ask first.')
    // Likely $0.90 is under $1.00, but with the margin it may cost more.
    expect(confirmRunText(est({ estimated_usd: 0.9, alignment_check_usd: null, confirm_above_usd: 1 }), 1)).toContain('likely about $0.90')
    expect(confirmRunText(est({ estimated_usd: 0.2 }), 0.5)).toBeNull()
  })

  it('says when the amount is a tenth of what is left of the cap rather than the one set', () => {
    expect(confirmRunText(est({ confirm_above_usd: 0.2 }), 0.5)).toBe(
      'This run may cost up to $1.38 (likely about $1.10). Runs that may cost more than $0.20 (a tenth of what is left of the monthly cap) ask first.')
  })

  it('never asks when the setting is off, the run is free or unpriced, or the cap refuses it anyway', () => {
    expect(confirmRunText(est({ confirm_above_usd: null }), 0)).toBeNull()
    expect(confirmRunText(est({ free: true }), 0.5)).toBeNull()
    expect(confirmRunText(est({ estimated_usd: null }), 0.5)).toBeNull()
    expect(confirmRunText(est({ monthly_refusal: true }), 0.5)).toBeNull()
  })
})
