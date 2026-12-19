import { describe, expect, it } from 'vitest'

import { askHelp } from './help'

describe('askHelp', () => {
  it('posts the question alone: no guide text, engine or model', async () => {
    const calls: { url: string; body: unknown }[] = []
    const f = (async (url: RequestInfo | URL, init?: RequestInit) => {
      calls.push({ url: String(url), body: JSON.parse(String(init?.body)) })
      return new Response(JSON.stringify({ answer: 'A.', section_ids: ['operations/the-job-queue'], covered: true }), {
        status: 200, headers: { 'content-type': 'application/json' },
      })
    }) as typeof fetch
    const answer = await askHelp('How do I cancel a job?', f)
    expect(calls).toEqual([{ url: '/api/help/ask', body: { question: 'How do I cancel a job?', chat_history: [] } }])
    expect(answer.section_ids).toEqual(['operations/the-job-queue'])
  })

  it('surfaces a refusal as an ApiError', async () => {
    const f = (async () => new Response(JSON.stringify({ error: { code: 'rate_limited', message: 'busy' } }), {
      status: 429, headers: { 'content-type': 'application/json' },
    })) as typeof fetch
    await expect(askHelp('Q?', f)).rejects.toMatchObject({ status: 429, code: 'rate_limited' })
  })
})
