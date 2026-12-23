import { afterAll, afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '../../api/client'
import { installFakeDom, propsOf, type FakeElement } from '../../testDom'
import { testJob } from '../../types/jobFixture'

const { doc } = installFakeDom()

const api = vi.hoisted(() => ({ getJob: vi.fn() }))
vi.mock('../../api/jobs', async (orig) => ({ ...(await orig<typeof import('../../api/jobs')>()), getJob: api.getJob }))
vi.mock('../../api/comic', () => ({
  comicApi: { sourceChapters: async () => ({ mode: 'adapter', source: 'alpha', series_id: 's1', imported_ids: [], chapters: [] }) },
}))
vi.mock('../../api/sourcesImport', () => ({ startChapterImport: async () => ({ job_id: 'sourceimport_1' }) }))
vi.mock('../sources/useSourcesJob', () => ({
  useSourcesJob: () => ({ status: 'done', result: { series_id: 's1', chapters: [{ chapter_id: 'c1', title: 'One' }] }, startError: null, error: null }),
}))

const { act, createElement } = await import('react')
const { createRoot } = await import('react-dom/client')
const { SourceChapterList } = await import('./SourceChapterList')

afterAll(() => vi.unstubAllGlobals())

let unmount = async () => {}
afterEach(async () => { await unmount() })

const importOne = async () => {
  const container = doc.body.appendChild(doc.createElement('div')) as FakeElement
  const root = createRoot(container as unknown as Element)
  unmount = async () => { await act(async () => root.unmount()) }
  await act(async () => root.render(createElement(SourceChapterList, { dramaId: 1, onImported: () => {} })))
  const button = () => container.find((e) => e.tagName === 'BUTTON' && e.textContent === 'Import')!
  await act(async () => propsOf(button()).onClick())
  return { button, text: () => container.textContent }
}

describe('importing one comic chapter', () => {
  it.each([
    ['failed', 'The site is down.'],
    ['partial', 'Only part of the work finished.'],
  ] as const)('shows a %s import', async (outcome, message) => {
    api.getJob.mockResolvedValue(testJob({ job_id: 'sourceimport_1', status: 'done', outcome, outcome_message: message }))
    const view = await importOne()
    expect(view.text()).toContain('The chapter was not imported')
    expect(view.text()).toContain(message)
  })

  it('stops being busy when the job is gone', async () => {
    api.getJob.mockRejectedValue(new ApiError(404, { code: 'not_found', message: 'No such job.' }))
    const view = await importOne()
    expect(propsOf(view.button()).disabled).toBe(false)
    expect(view.text()).toContain('No such job')
  })
})
