import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { SettingsOverview } from '../../types/settings'
import { OpenAICompatibleCard } from './OpenAICompatibleCard'

const card = (over: {
  address?: string | null; urlSet?: boolean; key?: boolean; model?: string; free?: boolean | null; atHome?: boolean
} = {}) => {
  const { address = null, urlSet = address !== null, key = false, model = '', free = null, atHome = free === true } = over
  const settings = {
    engine_keys: { openai_compatible: key, openai_compatible_url: urlSet },
    endpoints: { ollama_url: null, openai_compatible_url: address },
    preferences: { openai_compatible_model: model },
    openai_compatible_free: free,
    openai_compatible_at_home: atHome,
  } as unknown as SettingsOverview
  return renderToStaticMarkup(<OpenAICompatibleCard settings={settings} onSettings={() => undefined} />)
    .replaceAll('&#x27;', "'").replaceAll('&quot;', '"')
}

describe('OpenAI-compatible server card', () => {
  it('starts with the address alone: the key and the model belong to a server', () => {
    const empty = card()
    expect(empty).toContain('Not set up')
    expect(empty).toContain('Server address')
    expect(empty).not.toMatch(/API key|Model name|Test connection|Remove…/)
  })

  it('offers the key, the model and a test once an address is saved, and waits for a model to test', () => {
    const saved = card({ address: 'http://192.168.1.20:1234/v1', free: true })
    expect(saved).toContain('No model chosen yet')
    expect(saved).toMatch(/API key .*only if the server asks for one/)
    expect(saved).toContain('List models')
    expect(saved).toMatch(/<button[^>]*disabled=""[^>]*>Test connection/)
    expect(saved).toContain('Choose a model first.')
  })

  it('says a home server is free, with no warning about encryption', () => {
    const home = card({ address: 'http://192.168.1.20:1234/v1', model: 'qwen/qwen3-8b', free: true })
    expect(home).toContain('Free · qwen/qwen3-8b')
    expect(home).toContain('on your PC or home network')
    expect(home).not.toMatch(/unencrypted|Paid/)
  })

  it("says a public server is paid, that its prices aren't known and what that means for the cap", () => {
    const paid = card({ address: 'https://llm.example.com/v1', key: true, model: 'some-model', free: false })
    expect(paid).toContain('Paid · some-model')
    expect(paid).toMatch(/prices Baihe doesn't know.*the monthly cap can't stop this engine's own spending/)
    expect(paid).not.toContain('unencrypted')
    expect(card({ address: 'http://llm.example.com/v1', free: false })).toContain('unencrypted')
  })

  it("does not call the way to Ollama on this PC unencrypted because the model runs in Ollama's paid cloud", () => {
    const cloud = card({ address: 'http://localhost:11434/v1', model: 'gemma4:31b-cloud', free: false, atHome: true })
    expect(cloud).toContain('Paid · gemma4:31b-cloud')
    expect(cloud).not.toContain('unencrypted')
  })

  it("says so when .env holds an address that can't be used, without repeating it", () => {
    const broken = card({ urlSet: true })
    expect(broken).toMatch(/address set in \.env can't be used/)
    expect(broken).toContain('Remove…')
    expect(broken).not.toContain('Test connection')
  })
})
