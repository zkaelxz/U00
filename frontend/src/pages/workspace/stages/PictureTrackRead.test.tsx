import { afterAll, afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '../../../api/client'
import { installFakeDom, propsOf, type FakeElement } from '../../../testDom'
import { testJob } from '../../../types/jobFixture'

const { doc } = installFakeDom()

const api = vi.hoisted(() => ({ getJob: vi.fn(), readPictureTrack: vi.fn(async () => ({ job_id: 'picsub_1' })) }))
vi.mock('../../../api/jobs', async (orig) => ({ ...(await orig<typeof import('../../../api/jobs')>()), getJob: api.getJob }))
vi.mock('../../../api/subtitleImport', async (orig) => ({
  ...(await orig<typeof import('../../../api/subtitleImport')>()), readPictureTrack: api.readPictureTrack,
}))
const stage = vi.hoisted(() => ({ refetchDrama: vi.fn() }))
vi.mock('../StageContext', () => ({ useStage: () => ({ dramaId: 1, drama: { line_count: 0 }, refetchDrama: stage.refetchDrama }) }))

const { act, createElement } = await import('react')
const { createRoot } = await import('react-dom/client')
const { PictureTrackRead } = await import('./MetadataPanel')

afterAll(() => vi.unstubAllGlobals())

let unmount = async () => {}
afterEach(async () => { await unmount(); vi.clearAllMocks() })

const mount = async () => {
  const container = doc.body.appendChild(doc.createElement('div')) as FakeElement
  const root = createRoot(container as unknown as Element)
  unmount = async () => { await act(async () => root.unmount()) }
  await act(async () => root.render(createElement(PictureTrackRead, { index: 0, track: { codec: 'pgs', language: 'eng' } })))
  const button = () => container.find((e) => e.tagName === 'BUTTON')!
  return {
    button,
    text: () => container.textContent,
    press: () => act(async () => propsOf(button()).onClick()),
  }
}

describe('reading a picture track', () => {
  it('follows a second run under the same job id', async () => {
    api.getJob.mockResolvedValue(testJob({ job_id: 'picsub_1', status: 'done' }))
    const view = await mount()
    await view.press()
    await view.press()
    expect(api.getJob).toHaveBeenCalledTimes(2)
    expect(stage.refetchDrama).toHaveBeenCalledTimes(2)
  })

  it('stops being busy when the job is gone', async () => {
    api.getJob.mockRejectedValue(new ApiError(404, { code: 'not_found', message: 'No such job.' }))
    const view = await mount()
    await view.press()
    expect(propsOf(view.button()).disabled).toBe(false)
    expect(view.text()).not.toContain('Reading picture subtitles')
  })
})
