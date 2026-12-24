import { afterEach, describe, expect, it, vi } from 'vitest'

import type { TranslateEngine } from '../../../../types/translate'
import {
  CLOUD_NEEDS_REASON, engineBlockReason, loadPick, modelBlockReason, NEEDS_PAID_REASON, NO_KEY_REASON, NO_PICK, NO_SERVER_REASON, savePick, usablePick,
} from './lineAiPick'

const eng = (over: Partial<TranslateEngine> = {}): TranslateEngine => ({
  name: 'claude', label: 'Paid, cloud.', free: false, models: ['m1', 'm2'], key_configured: true, model_labels: {}, cloud_models: [], package_installed: true, price_unknown: false, ...over,
})
const claude = eng()
const ollama = eng({ name: 'ollama', free: false, models: ['gemma', 'cloud-x'], cloud_models: ['cloud-x'] })

function stubStorage(store: Record<string, string> = {}) {
  vi.stubGlobal('localStorage', {
    getItem: (k: string) => store[k] ?? null,
    setItem: (k: string, v: string) => { store[k] = v },
    removeItem: (k: string) => { delete store[k] },
  })
  return store
}

afterEach(() => vi.unstubAllGlobals())

describe('engineBlockReason', () => {
  it('blocks an engine without a key, and a paid one without the permission', () => {
    expect(engineBlockReason(eng({ key_configured: false }), true)).toBe(NO_KEY_REASON)
    expect(engineBlockReason(claude, false)).toBe(NEEDS_PAID_REASON)
    expect(engineBlockReason(claude, true)).toBeNull()
  })
  it('asks for a server, not a key, for the OpenAI-compatible engine, and holds a paid one to the permission', () => {
    const compatible = eng({ name: 'openai_compatible', price_unknown: true })
    expect(engineBlockReason({ ...compatible, key_configured: false }, true)).toBe(NO_SERVER_REASON)
    expect(engineBlockReason(compatible, false)).toBe(NEEDS_PAID_REASON)
    expect(engineBlockReason({ ...compatible, free: true, price_unknown: false }, false)).toBeNull()
  })
  it('lets Ollama through without the paid permission although it is billed, for every line AI tool', () => {
    expect(engineBlockReason(ollama, false)).toBeNull()
  })
})

describe('modelBlockReason', () => {
  it('holds an Ollama cloud tag to the paid permission', () => {
    expect(modelBlockReason(ollama, 'cloud-x', false)).toBe(CLOUD_NEEDS_REASON)
    expect(modelBlockReason(ollama, 'cloud-x', true)).toBeNull()
    expect(modelBlockReason(ollama, 'gemma', false)).toBeNull()
    expect(modelBlockReason({ ...ollama, cloud_models: ['gemma4:31b-cloud'] }, 'gemma4:31b-cloud', false)).toBeNull()
  })
})

describe('usablePick', () => {
  const engines = [claude, ollama]
  it('keeps a pick that still works', () => {
    expect(usablePick({ engine: 'claude', model: 'm2' }, engines, true)).toEqual({ engine: 'claude', model: 'm2' })
  })
  it('falls back to the default for an unknown, keyless or forbidden engine', () => {
    expect(usablePick({ engine: 'gone', model: '' }, engines, true)).toEqual(NO_PICK)
    expect(usablePick({ engine: 'claude', model: '' }, [eng({ key_configured: false })], true)).toEqual(NO_PICK)
    expect(usablePick({ engine: 'claude', model: '' }, engines, false)).toEqual(NO_PICK)
  })
  it('keeps a free engine pick for a member without the paid permission', () => {
    expect(usablePick({ engine: 'ollama', model: '' }, engines, false)).toEqual({ engine: 'ollama', model: '' })
  })
  it('drops only the model when the engine stays valid but the model does not', () => {
    expect(usablePick({ engine: 'claude', model: 'old' }, engines, true)).toEqual({ engine: 'claude', model: '' })
    expect(usablePick({ engine: 'ollama', model: 'cloud-x' }, engines, false)).toEqual({ engine: 'ollama', model: '' })
    // Their own Ollama key opens cloud models, but not a paid engine.
    expect(usablePick({ engine: 'ollama', model: 'cloud-x' }, engines, false, true)).toEqual({ engine: 'ollama', model: 'cloud-x' })
    expect(usablePick({ engine: 'claude', model: '' }, engines, false, true)).toEqual(NO_PICK)
  })
  it('keeps a typed model for an engine without a model list', () => {
    const free = eng({ name: 'deepseek', models: null })
    expect(usablePick({ engine: 'deepseek', model: 'deepseek-chat' }, [free], true).model).toBe('deepseek-chat')
  })
  it('uses the default when the engine list is empty', () => {
    expect(usablePick({ engine: 'claude', model: '' }, [], true)).toEqual(NO_PICK)
  })
})

describe('remembered pick', () => {
  it('round-trips through localStorage and clears on the default', () => {
    const store = stubStorage()
    savePick({ engine: 'claude', model: 'm1' })
    expect(loadPick()).toEqual({ engine: 'claude', model: 'm1' })
    savePick(NO_PICK)
    expect(Object.keys(store)).toEqual([])
    expect(loadPick()).toEqual(NO_PICK)
  })
  it('ignores a corrupt value', () => {
    stubStorage({ 'baihe.review.lineAiPick': '{"engine":5}' })
    expect(loadPick()).toEqual(NO_PICK)
    stubStorage({ 'baihe.review.lineAiPick': 'not json' })
    expect(loadPick()).toEqual(NO_PICK)
  })
  it('survives storage that throws', () => {
    vi.stubGlobal('localStorage', {
      getItem: () => { throw new Error('blocked') },
      setItem: () => { throw new Error('blocked') },
      removeItem: () => { throw new Error('blocked') },
    })
    expect(loadPick()).toEqual(NO_PICK)
    expect(() => savePick({ engine: 'claude', model: '' })).not.toThrow()
  })
})
