// What was typed under a title's id belongs to the title it was typed for: a restored library can give the id to another one.
import { afterAll, afterEach, beforeEach, expect, it, vi } from 'vitest'

import { installFakeDom, type FakeElement } from '../../testDom'

const { doc, stored } = installFakeDom()
const FIRST = '2026-01-02T03:04:05.000001'
const title = { id: 7, created_at: FIRST as string | null }
vi.mock('../../api/client', async (orig) => {
  const real = await orig<typeof import('../../api/client')>()
  return { ...real, api: { ...real.api, getDrama: async () => ({ ...title }) } }
})

const { act, createElement, useEffect, useState } = await import('react')
const { createRoot } = await import('react-dom/client')
const { useDrama } = await import('./useDrama')
const { draftKey, useStageDraft } = await import('../../hooks/useStageDraft')

const SHAPE = { names: '' }

function Form({ type }: { type?: string }) {
  const { draft, save } = useStageDraft(7, 'transcribe', SHAPE)
  const [names] = useState(type ?? draft.names ?? '')
  useEffect(() => save({ names }), [save, names])
  return createElement('p', null, names || 'empty')
}
function Page(props: { type?: string }) {
  return useDrama(7).drama && createElement(Form, props)
}

/** Opens the title's page once and leaves it again; what its form showed. */
async function open(type?: string) {
  const box = doc.body.appendChild(doc.createElement('div')) as FakeElement
  const root = createRoot(box as unknown as Element)
  await act(async () => root.render(createElement(Page, { type })))
  const shown = box.textContent
  await act(async () => root.unmount())
  return shown
}
const keep = (id: number, stage: string, names: string) => stored.set(draftKey(id, stage), JSON.stringify({ v: 1, values: { names } }))

beforeEach(() => {
  title.created_at = FIRST
})
afterEach(() => stored.clear())
afterAll(() => vi.unstubAllGlobals())

it('gives a title its own draft back', async () => {
  await open('Alex')
  expect(await open()).toBe('Alex')
})

it('starts clean for another title that got the id, in every stage, and leaves other titles alone', async () => {
  await open('Alex')
  keep(7, 'review.merge', 'Alex')
  keep(70, 'transcribe', 'Sam')
  title.created_at = '2026-03-04T05:06:07.000001'
  expect(await open()).toBe('empty')
  expect(stored.has(draftKey(7, 'review.merge'))).toBe(false)
  expect(stored.has(draftKey(70, 'transcribe'))).toBe(true)
  // From here on the id's drafts are the new title's.
  await open('Sam')
  expect(await open()).toBe('Sam')
})

it('keeps a draft from before the title was noted, and one whose title has no creation time', async () => {
  keep(7, 'transcribe', 'Alex')
  expect(await open()).toBe('Alex')
  title.created_at = null
  expect(await open()).toBe('Alex')
})
