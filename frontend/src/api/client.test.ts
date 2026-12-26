import { describe, expect, it, vi } from 'vitest'

import { api, ApiError, buildDramaQuery, withSignal } from './client'
import { captureSnapshot, resetCaptureForTests } from '../report/capture'

function fakeFetch(status: number, body: unknown, calls: string[] = []): typeof fetch {
  return (async (input: RequestInfo | URL) => {
    calls.push(String(input))
    return new Response(typeof body === 'string' ? body : JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    })
  }) as typeof fetch
}

describe('buildDramaQuery', () => {
  it('omits empty filters and repeats tags', () => {
    expect(buildDramaQuery({ search: 'moon', status: '', tag: ['bl', 'wuxia'] })).toBe(
      '?search=moon&tag=bl&tag=wuxia',
    )
    expect(buildDramaQuery({})).toBe('')
  })
})

describe('api client', () => {
  it('returns the parsed body on success', async () => {
    const calls: string[] = []
    const body = { items: [], count: 0 }
    await expect(api.listDramas({ search: 'x' }, fakeFetch(200, body, calls))).resolves.toEqual(body)
    expect(calls).toEqual(['/api/library/dramas?search=x'])
  })

  it('turns the API error shape into an ApiError', async () => {
    const err = await api
      .getDrama(9, fakeFetch(404, { error: { code: 'not_found', message: 'No title with id 9.' } }))
      .catch((e) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(404)
    expect(err.code).toBe('not_found')
    expect(err.message).toBe('No title with id 9.')
  })

  it('copes with a non-JSON error body', async () => {
    const err = await api.health(fakeFetch(502, '<html>Bad Gateway</html>')).catch((e) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(502)
    expect(err.code).toBe('internal_error')
  })

  it('throws on a 2xx body that is not JSON instead of returning null', async () => {
    const err = await api.health(fakeFetch(200, '<html>proxy page</html>')).catch((e) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(err.code).toBe('bad_response')
  })

  it('still accepts an empty 2xx body', async () => {
    const empty = (async () => new Response(null, { status: 204 })) as typeof fetch
    await expect(api.health(empty)).resolves.toBeNull()
  })

  it('ends a request whose body stalls after the headers', async () => {
    resetCaptureForTests()
    vi.useFakeTimers()
    try {
      const stalled = ((_url: string, init: RequestInit) => {
        const stream = new ReadableStream({
          start(controller) {
            init.signal?.addEventListener('abort', () => controller.error(new DOMException('x', 'AbortError')))
          },
        })
        return Promise.resolve(new Response(stream, { status: 200 }))
      }) as unknown as typeof fetch
      const pending = api.health(stalled).catch((e) => e)
      await vi.advanceTimersByTimeAsync(121_000)
      const err = await pending
      expect(err).toBeInstanceOf(ApiError)
      expect(err.code).toBe('timeout')
      expect(captureSnapshot().failed_requests.map((r) => r.code)).toEqual(['timeout'])
    } finally {
      vi.useRealTimers()
    }
  })

  // A 200 whose body errors part way, as when the connection drops.
  const bodyFails = (cause: Error) =>
    (async () => new Response(new ReadableStream({ start: (c) => c.error(cause) }), { status: 200 })) as typeof fetch

  it('fails a 2xx whose body breaks mid-read, and records it', async () => {
    resetCaptureForTests()
    const err = await api.health(bodyFails(new TypeError('network error'))).catch((e) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(err.code).toBe('network_error')
    expect(captureSnapshot().failed_requests.map((r) => r.code)).toEqual(['network_error'])
  })

  it('does not record a cancel during the body as a failure', async () => {
    resetCaptureForTests()
    const ctl = new AbortController()
    const cancellable = (async (_url: string, init: RequestInit) => {
      const stream = new ReadableStream({
        start(c) {
          init.signal?.addEventListener('abort', () => c.error(new DOMException('aborted', 'AbortError')))
        },
      })
      return new Response(stream, { status: 200 })
    }) as unknown as typeof fetch
    const pending = api.health(withSignal(ctl.signal, cancellable)).catch((e) => e)
    await new Promise((resolve) => setTimeout(resolve)) // let the headers arrive first
    ctl.abort()
    const err = await pending
    expect(err.code).toBe('network_error')
    expect(captureSnapshot().failed_requests).toEqual([])
  })

  it('reports an unreachable server as a network error', async () => {
    const down = (async () => {
      throw new TypeError('fetch failed')
    }) as typeof fetch
    const err = await api.health(down).catch((e) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(err.code).toBe('network_error')
  })
})

describe('error mapping inputs', () => {
  it('records the request method on the ApiError', async () => {
    const body = { error: { code: 'validation_error', message: '2000 characters max' } }
    const read = await api.getDrama(1, fakeFetch(422, body)).catch((e) => e)
    expect(read.method).toBe('GET')
    const { postJson } = await import('./client')
    const write = (await postJson('/api/x', {}, fakeFetch(422, body)).catch((e) => e)) as ApiError
    expect([write.status, write.method, write.message]).toEqual([422, 'POST', '2000 characters max'])
  })

  it('a thrown fetch becomes a network_error', async () => {
    const down = (async () => { throw new TypeError('Failed to fetch') }) as typeof fetch
    const err = await api.getDrama(1, down).catch((e) => e)
    expect([err.status, err.code, err.method]).toEqual([0, 'network_error', 'GET'])
  })

  it('a request that never answers ends as a timeout error', async () => {
    vi.useFakeTimers()
    try {
      const hung = ((_: RequestInfo | URL, init?: RequestInit) =>
        new Promise((_res, rej) => {
          init?.signal?.addEventListener('abort', () => rej(new DOMException('aborted', 'AbortError')))
        })) as typeof fetch
      const { postJson } = await import('./client')
      const pending = postJson('/api/x', {}, hung).catch((e) => e as ApiError)
      await vi.advanceTimersByTimeAsync(120_000)
      const err = (await pending) as ApiError
      expect([err.status, err.code, err.method]).toEqual([0, 'timeout', 'POST'])
    } finally {
      vi.useRealTimers()
    }
  })

  it('a HEAD probe that never answers ends instead of hanging', async () => {
    vi.useFakeTimers()
    try {
      const hung = ((_: RequestInfo | URL, init?: RequestInit) =>
        new Promise((_res, rej) => {
          init?.signal?.addEventListener('abort', () => rej(new DOMException('aborted', 'AbortError')))
        })) as typeof fetch
      const { headStatus } = await import('./client')
      let settled = false
      const pending = headStatus('/api/x', hung).then(() => 'answered', () => 'rejected').finally(() => { settled = true })
      await vi.advanceTimersByTimeAsync(120_000)
      expect(settled).toBe(true)
      expect(await pending).toBe('rejected')
    } finally {
      vi.useRealTimers()
    }
  })

  it('an upload still sending after the timeout is not cut off', async () => {
    vi.useFakeTimers()
    try {
      let aborted = false
      const slow = ((_: RequestInfo | URL, init?: RequestInit) =>
        new Promise((res) => {
          init?.signal?.addEventListener('abort', () => (aborted = true))
          setTimeout(() => res(new Response('{}', { status: 200 })), 600_000)
        })) as typeof fetch
      const { postMultipart } = await import('./client')
      const pending = postMultipart('/api/up', new FormData(), slow)
      await vi.advanceTimersByTimeAsync(600_000)
      expect(await pending).toEqual({})
      expect(aborted).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })
})
