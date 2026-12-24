import { describe, expect, it, vi } from 'vitest'

import { ApiError } from '../../api/client'
import { listCompatibleModels, testEngine } from '../../api/engineRouting'
import { keyWritesRefused, SESSION_ENDED } from '../../components/errorMessages'
import { checkAddress, compatibleError, isUnlisted, modelListNote } from './openaiCompatible'

const refused = (status: number, message = '', code = 'x') => new ApiError(status, { code, message })

describe('the server address', () => {
  it('needs http:// or https:// and no user name or password', () => {
    expect(checkAddress('http://localhost:1234/v1')).toBeNull()
    expect(checkAddress(' https://openrouter.ai/api/v1 ')).toBeNull()
    expect(checkAddress('localhost:1234/v1')).toMatch(/Start the address with http/)
    expect(checkAddress('ftp://192.168.1.20/v1')).toMatch(/Start the address with http/)
    expect(checkAddress('https://name:pass@llm.example.com/v1')).toMatch(/user name or password/i)
    expect(checkAddress('  ')).toMatch(/Enter an address/)
  })
})

describe('the model list', () => {
  it('says how many models there are and how many names were left out', () => {
    expect(modelListNote({ models: ['a', 'b'], hidden: 0 })).toBe('The server lists 2 models.')
    expect(modelListNote({ models: ['a'], hidden: 1 })).toBe("The server lists 1 model. 1 more has a name Baihe can't use.")
    expect(modelListNote({ models: [], hidden: 0 })).toBe("The server lists no models. Type the model's name instead.")
    expect(modelListNote({ models: [], hidden: 3 })).toMatch(/no models Baihe can use.*3 more have names/)
  })

  it('warns about a saved model only when the server gave a list without it', () => {
    expect(isUnlisted({ models: ['a'], hidden: 0 }, 'b')).toBe(true)
    expect(isUnlisted({ models: ['a'], hidden: 0 }, 'a')).toBe(false)
    expect(isUnlisted({ models: ['a'], hidden: 0 }, '')).toBe(false)
    expect(isUnlisted({ models: [], hidden: 0 }, 'b')).toBe(false)
    expect(isUnlisted(null, 'b')).toBe(false)
  })

  it('is asked for as a PC-only call that names no address', async () => {
    const fetcher = vi.fn(async () => new Response(JSON.stringify({ models: ['a'], hidden: 0 })))
    expect(await listCompatibleModels(fetcher as unknown as typeof fetch)).toEqual({ models: ['a'], hidden: 0 })
    const [url, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toBe('/api/settings/engine-routing/compatible-models')
    expect(init.method).toBe('POST')
    expect(JSON.parse(String(init.body))).toEqual({})
    expect(new Headers(init.headers).get('X-Baihe-Local')).toBe('1')
  })
})

describe('what a failed call says', () => {
  it("shows the server's sentence, but nothing that looks like a key or a path", () => {
    const said = 'The OpenAI-compatible server did not answer. Check that it is running and that its address in Settings is right.'
    expect(compatibleError(refused(503, said))).toBe(said)
    for (const leak of ['bad file /home/alex/models/x.gguf', 'refused Bearer abc123', 'sk-test-SECRET123 is wrong']) {
      expect(compatibleError(refused(503, leak))).toBe("That didn't work. Check the address, key and model, then try again.")
    }
  })

  it('tells a refused PC-only write, an ended session, a slow server and a stopped Baihe apart', () => {
    expect(compatibleError(refused(403))).toBe(keyWritesRefused())
    expect(compatibleError(refused(403, '', 'csrf_failed'))).toBe(SESSION_ENDED)
    expect(compatibleError(refused(0, '', 'timeout'))).toMatch(/loading a large model/)
    expect(compatibleError(refused(0, '', 'network_error'))).not.toMatch(/loading a large model/)
    expect(compatibleError(new Error('raw detail'))).not.toContain('raw detail')
  })
})

it('tests the engine through the route every engine uses', async () => {
  const fetcher = vi.fn(async () => new Response('{}'))
  await testEngine('openai_compatible', fetcher as unknown as typeof fetch)
  expect((fetcher.mock.calls[0] as unknown as [string])[0]).toBe('/api/settings/engine-routing/engines/openai_compatible/test')
})
