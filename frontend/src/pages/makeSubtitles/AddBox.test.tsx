import type { ReactElement } from 'react'
import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { installFakeDom, propsOf, type FakeElement } from '../../testDom'


// Mounts the Add box and its run with the real React DOM client over the DOM stand-in.
const { doc, win, stored } = installFakeDom()

const api = vi.hoisted(() => ({
  createDrama: vi.fn(async () => ({ id: 9 })),
  uploadAndTranscribe: vi.fn(async () => ({ job_id: 'transcribe_9' })),
  startTranslateRun: vi.fn(async () => ({ job_id: 'translate_7' })),
  probeJob: vi.fn((_id: string): Promise<null> => Promise.resolve(null)),
}))
vi.mock('../../api/library', async (orig) => ({ ...(await orig<typeof import('../../api/library')>()), createDrama: api.createDrama }))
vi.mock('../../api/workspace', async (orig) => ({ ...(await orig<typeof import('../../api/workspace')>()), uploadAndTranscribe: api.uploadAndTranscribe }))
vi.mock('../../api/translateStage', async (orig) => ({
  ...(await orig<typeof import('../../api/translateStage')>()),
  getTranslateConfig: vi.fn(async () => ({})),
  startTranslateRun: api.startTranslateRun,
}))
vi.mock('../../api/jobs', async (orig) => ({ ...(await orig<typeof import('../../api/jobs')>()), probeJob: api.probeJob, cancelJob: vi.fn(async () => undefined) }))
vi.mock('../../api/translate', async (orig) => {
  const real = await orig<typeof import('../../api/translate')>()
  return {
    ...real,
    translateApi: { ...real.translateApi, engineList: vi.fn(async () => ({ items: [{ name: 'deepseek' }, { name: 'claude' }], default_engine: 'deepseek' })) },
  }
})
vi.mock('../../api/settings', async (orig) => ({
  ...(await orig<typeof import('../../api/settings')>()),
  getSettings: vi.fn(async () => ({ preferences: { default_locale: 'en-US' } })),
}))
// Job progress arrives over the event stream, which these tests have no use for.
vi.mock('../../hooks/useJob', async (orig) => ({ ...(await orig<typeof import('../../hooks/useJob')>()), useJob: () => ({ job: null }) }))

// The box's own plan views are stood in for, so a test reaches their buttons' handlers directly.
const shown = vi.hoisted(() => ({ linkPlan: null as null | { onOnlyAdd: () => void }, filePlan: null as null | { onOnlyAdd: () => void } }))
vi.mock('./QuickVideoLink', () => ({
  QuickVideoLinkPlan: (p: { onOnlyAdd: () => void }) => { shown.linkPlan = p; return <i data-stub="link-plan" /> },
  QuickVideoRuns: () => null,
}))
vi.mock('./MakeSubtitles', async (orig) => ({
  ...(await orig<typeof import('./MakeSubtitles')>()),
  FilePlan: (p: { onOnlyAdd: () => void }) => { shown.filePlan = p; return <i data-stub="file-plan" /> },
}))

const { act, createElement } = await import('react')
const { createRoot } = await import('react-dom/client')
const { AddBox, ADD_LINK_ID } = await import('./AddBox')
const { clearHandoff, peekHandoff } = await import('./addBoxModel')

afterAll(() => vi.unstubAllGlobals())

type Root = ReturnType<typeof createRoot>
let root: Root | null = null
let container: FakeElement
const mount = async (el: ReactElement) => {
  container = doc.body.appendChild(doc.createElement('div')) as FakeElement
  root = createRoot(container as unknown as Element)
  await act(async () => root!.render(el))
}
const byStub = (name: string) => container.find((e) => e.getAttribute('data-stub') === name)

beforeEach(() => {
  stored.clear()
  vi.clearAllMocks()
  // Never answers unless a test says so: the saved run's job is neither found nor lost.
  api.probeJob.mockImplementation(() => new Promise(() => undefined))
  shown.linkPlan = null
  shown.filePlan = null
})
afterEach(async () => {
  await act(async () => root?.unmount())
  root = null
})

describe('the box after Only add it', () => {
  afterEach(() => clearHandoff(peekHandoff('new-title')))

  it('is empty again after handing a link to New title', async () => {
    await mount(createElement(AddBox, {}))
    const field = () => container.find((e) => e.getAttribute('id') === ADD_LINK_ID)
    const link = 'https://www.youtube.com/watch?v=abc'
    await act(async () => {
      propsOf(field()).onPaste()
      propsOf(field()).onChange({ target: { value: link } })
    })
    expect(byStub('link-plan')).not.toBeNull()

    await act(async () => shown.linkPlan!.onOnlyAdd())
    expect(peekHandoff('new-title')?.start).toEqual({ link })
    expect(win.location.hash).toBe('#/library')
    expect(propsOf(field()).value).toBe('')
    expect(byStub('link-plan')).toBeNull()
  })

  it('is empty again after handing a file to New title, and the same file can be chosen again', async () => {
    await mount(createElement(AddBox, {}))
    const input = container.find((e) => e.getAttribute('aria-label') === 'Audio or video file')!
    input.value = 'C:\\fakepath\\ep1.mp4'
    await act(async () => propsOf(input).onChange({ target: { files: [new File(['abc'], 'ep1.mp4')] } }))
    expect(byStub('file-plan')).not.toBeNull()

    await act(async () => shown.filePlan!.onOnlyAdd())
    expect(peekHandoff('new-title')?.start).toEqual({ fileName: 'ep1.mp4' })
    expect(byStub('file-plan')).toBeNull()
    expect(input.value).toBe('')
  })

  it('does not take a link on Enter while an input method is composing', async () => {
    await mount(createElement(AddBox, {}))
    const field = () => container.find((e) => e.getAttribute('id') === ADD_LINK_ID)
    const enter = (isComposing: boolean) => propsOf(field()).onKeyDown({ key: 'Enter', nativeEvent: { isComposing }, preventDefault() {} })
    await act(async () => propsOf(field()).onChange({ target: { value: 'https://a.example/1' } }))
    await act(async () => enter(true))
    expect(byStub('link-plan')).toBeNull()
    await act(async () => enter(false))
    expect(byStub('link-plan')).not.toBeNull()
  })
})
