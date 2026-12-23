import { afterAll, describe, expect, it, vi } from 'vitest'

import { ApiError } from '../../api/client'
import { installFakeDom, type FakeElement } from '../../testDom'
import type { FileRun } from './useFileRun'

const { doc } = installFakeDom()

vi.mock('../../api/jobs', async (orig) => ({
  ...(await orig<typeof import('../../api/jobs')>()),
  getJob: vi.fn(async () => { throw new ApiError(404, { code: 'not_found', message: 'No such job.' }) }),
}))
vi.mock('../../api/library', async (orig) => ({ ...(await orig<typeof import('../../api/library')>()), createDrama: async () => ({ id: 9 }) }))
vi.mock('../../api/workspace', async (orig) => ({ ...(await orig<typeof import('../../api/workspace')>()), uploadAndTranscribe: async () => ({ job_id: 'transcribe_9' }) }))
vi.mock('../../api/queue', async (orig) => ({ ...(await orig<typeof import('../../api/queue')>()), startFileRun: async () => ({}) }))
vi.mock('../../api/translate', async (orig) => {
  const real = await orig<typeof import('../../api/translate')>()
  return { ...real, translateApi: { ...real.translateApi, engineList: async () => ({ items: [{ name: 'deepseek' }], default_engine: 'deepseek' }) } }
})
vi.mock('../../api/settings', async (orig) => ({ ...(await orig<typeof import('../../api/settings')>()), getSettings: async () => ({ preferences: {} }) }))

const { act, createElement } = await import('react')
const { createRoot } = await import('react-dom/client')
const { useFileRun } = await import('./useFileRun')

afterAll(() => vi.unstubAllGlobals())

describe('the file run', () => {
  it('leaves its running state when its job is gone', async () => {
    let run = null as null | FileRun
    function Probe() {
      // eslint-disable-next-line react/globals -- the test reads the hook's latest value
      run = useFileRun()
      return null
    }
    const root = createRoot(doc.body.appendChild(doc.createElement('div')) as FakeElement as unknown as Element)
    await act(async () => root.render(createElement(Probe)))
    await act(async () => run!.start({ file: new File(['a'], 'ep1.mp3'), engine: '', language: 'zh', title: '', variant: '' }))
    expect(run!.flow.phase).not.toBe('running')
    await act(async () => root.unmount())
  })
})
