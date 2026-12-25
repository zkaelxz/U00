import { beforeEach, describe, expect, it, vi } from 'vitest'

import { trackWith } from './trackChoice'

const { calls, flags } = vi.hoisted(() => ({ calls: [] as string[], flags: { saveFails: false, alreadySaved: false } }))
vi.mock('../../api/sourcesImport', () => ({
  trackSeries: vi.fn(async (source: string, id: string, drama?: number | null) => {
    calls.push(`track ${source}:${id} into ${drama ?? 'none'}`)
    return [{ source, series_id: id, step: 'tracked', save_cbz: flags.alreadySaved }]
  }),
}))
vi.mock('../../api/sources', () => ({
  setTrackedAutoImport: vi.fn(async (source: string, id: string, on: boolean | null) => {
    calls.push(`auto-import ${String(on)}`)
    return [{ source, series_id: id, step: 'auto-import' }]
  }),
  setTrackedSave: vi.fn(async (source: string, id: string, on: boolean) => {
    calls.push(`save-cbz ${String(on)}`)
    if (flags.saveFails) throw new Error('Someone else saves this series')
    return [{ source, series_id: id, step: 'save-cbz' }]
  }),
}))


describe('Track with a choice', () => {
  beforeEach(() => {
    calls.length = 0
    flags.saveFails = false
    flags.alreadySaved = false
  })

  it('Tell me only tracks the series', async () => {
    const { list, afterError } = await trackWith('alpha', 's1', null, 'tell')
    expect(calls).toEqual(['track alpha:s1 into none'])
    expect(list).toEqual([{ source: 'alpha', series_id: 's1', step: 'tracked', save_cbz: false }])
    expect(afterError).toBeNull()
  })

  it('Save as a file also turns on saving new chapters as CBZ, and answers with that last list', async () => {
    const { list } = await trackWith('alpha', 's1', null, 'save')
    expect(calls).toEqual(['track alpha:s1 into none', 'save-cbz true'])
    expect(list).toEqual([{ source: 'alpha', series_id: 's1', step: 'save-cbz' }])
  })

  it('tracked into a title, new chapters are downloaded as before', async () => {
    await trackWith('alpha', 's1', 21, 'save')
    expect(calls).toEqual(['track alpha:s1 into 21', 'auto-import true', 'save-cbz true'])
  })

  it('a refused Save as a file still answers with the tracked list, and the error beside it', async () => {
    flags.saveFails = true
    const { list, afterError } = await trackWith('alpha', 's1', null, 'save')
    expect(list).toEqual([{ source: 'alpha', series_id: 's1', step: 'tracked', save_cbz: false }])
    expect(String(afterError)).toContain('Someone else saves this series')
  })

  it('does not ask again to save a series that is already saved as CBZ', async () => {
    flags.alreadySaved = true
    await trackWith('alpha', 's1', null, 'save')
    expect(calls).toEqual(['track alpha:s1 into none'])
  })
})
