// Every series picker asks before a private title joins a series everyone sees; the server refuses until then.
import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '../api/client'
import type { DramaDetail, DramaSummary } from '../api/types'
import type { AdminJob } from '../pages/libraryAdmin/useAdminJob'
import { installFakeDom, propsOf, type FakeElement } from '../testDom'

const { doc } = installFakeDom()
const api = vi.hoisted(() => ({ setDramaSeries: vi.fn(), bulkSetSeries: vi.fn() }))
vi.mock('../api/library', async (orig) => ({ ...(await orig<typeof import('../api/library')>()), setDramaSeries: api.setDramaSeries }))
vi.mock('../api/libraryAdmin', async (orig) => ({ ...(await orig<typeof import('../api/libraryAdmin')>()), bulkSetSeries: api.bulkSetSeries }))
vi.mock('../api/series', async (orig) => ({
  ...(await orig<typeof import('../api/series')>()), listAllSeries: async () => ({ items: [{ id: 7, name: 'Saga' }] }),
}))
const idle = vi.hoisted(() => ({ active: false, done: false, job: null, startError: null }))
vi.mock('../pages/libraryAdmin/useAdminJob', () => ({ useAdminJob: () => idle }))
vi.mock('../pages/libraryAdmin/AdminJobLine', () => ({ AdminJobLine: () => null }))
// The fake DOM has no layout to measure.
vi.mock('../hooks/usePublishedHeight', () => ({ usePublishedHeight: () => () => {} }))

const { act, createElement } = await import('react')
const { createRoot } = await import('react-dom/client')
const { DramaSeriesRow } = await import('./DramaSeriesRow')
const { SelectionBar } = await import('../pages/libraryAdmin/SelectionBar')
const { SeriesAssign } = await import('../pages/workspace/stages/SeriesAssign')
const { StageContext } = await import('../pages/workspace/StageContext')

afterAll(() => vi.unstubAllGlobals())

const drama = { id: 1, title_en: 'Moon', series_id: null, media_type: 'audio_drama' } as unknown as DramaDetail
const QUESTION = 'This title is private. Adding it to a shared series lets everyone see it.'
const asksToShare = () => new ApiError(422, { code: 'invalid_input', message: QUESTION, details: { reason: 'confirm_share' } })

let unmount = async () => {}
beforeEach(() => { for (const f of [api.setDramaSeries, api.bulkSetSeries]) f.mockReset() })
afterEach(async () => { await unmount() })

async function open(el: Parameters<ReturnType<typeof createRoot>['render']>[0]) {
  const box = doc.body.appendChild(doc.createElement('div')) as FakeElement
  const root = createRoot(box as unknown as Element)
  unmount = () => act(async () => root.unmount())
  await act(async () => root.render(el))
  const button = (text: string) => box.find((e) => e.tagName === 'BUTTON' && e.textContent === text)
  return {
    text: () => box.textContent,
    press: (text: string) => act(async () => { propsOf(button(text)).onClick() }),
    canPress: (text: string) => !(propsOf(button(text)) as unknown as { disabled?: boolean }).disabled,
    // The series picker is the select that offers "+ New series…".
    pick: (value: string) => act(async () => {
      propsOf(box.find((e) => e.tagName === 'SELECT' && e.textContent.includes('+ New series…'))).onChange({ target: { value } } as never)
    }),
  }
}

describe('the pickers of one title', () => {
  const onChanged = vi.fn()
  const refetchDrama = vi.fn()
  const row = () => createElement(DramaSeriesRow, { drama, onChanged })
  const box = () => createElement(
    StageContext.Provider, { value: { dramaId: 1, drama, refetchDrama, onJobDone: () => {}, simple: false } }, createElement(SeriesAssign))

  const PICKERS = [
    { name: 'the title popup', el: row, edit: 'Add to series…', save: 'Save', moved: onChanged },
    { name: 'the glossary box', el: box, edit: null, save: 'Move to this series', moved: refetchDrama },
  ]
  const choose = async ({ el, edit, save }: (typeof PICKERS)[number]) => {
    const page = await open(el())
    if (edit) await page.press(edit)
    await page.pick('7')
    await page.press(save)
    return page
  }

  it.each(PICKERS)('$name asks first, and adds the title only on the go-ahead', async (picker) => {
    picker.moved.mockReset()
    api.setDramaSeries.mockRejectedValueOnce(asksToShare()).mockResolvedValueOnce({ ...drama, series_id: 7 })
    const page = await choose(picker)
    expect(api.setDramaSeries).toHaveBeenCalledWith(1, { series_id: 7 })
    expect(page.text()).toContain(QUESTION)
    expect(picker.moved).not.toHaveBeenCalled()

    await page.press('Add and share')
    expect(api.setDramaSeries).toHaveBeenLastCalledWith(1, { series_id: 7, confirm_share: true })
    expect(picker.moved).toHaveBeenCalledTimes(1)
    expect(page.text()).not.toContain(QUESTION)
  })

  // The question can open right under the finger that pressed Save.
  it.each(PICKERS)('$name does not take the second press of a double click for the answer', async (picker) => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      api.setDramaSeries.mockRejectedValue(asksToShare())
      const page = await choose(picker)
      expect(page.canPress('Add and share')).toBe(false)
      await act(async () => { vi.advanceTimersByTime(1000) })
      expect(page.canPress('Add and share')).toBe(true)
    } finally {
      vi.useRealTimers()
    }
  })

  it.each(PICKERS)('$name drops the question when another choice is made', async (picker) => {
    api.setDramaSeries.mockRejectedValue(asksToShare())
    const page = await choose(picker)
    await page.pick('new')
    expect(page.text()).not.toContain(QUESTION)
    expect(api.setDramaSeries).toHaveBeenCalledTimes(1)
  })

  it.each(PICKERS)('$name shows the question in place of an earlier error, and an error in place of the question', async (picker) => {
    const failed = new ApiError(409, { code: 'conflict', message: 'That series went private.', details: null })
    api.setDramaSeries.mockRejectedValueOnce(failed).mockRejectedValueOnce(asksToShare()).mockRejectedValueOnce(failed)
    const page = await choose(picker)
    expect(page.text()).toContain('That series went private.')
    await page.press(picker.save)
    expect(page.text()).toContain(QUESTION)
    expect(page.text()).not.toContain('That series went private.')
    await page.press('Add and share')
    expect(page.text()).toContain('That series went private.')
    expect(page.text()).not.toContain(QUESTION)
  })
})

describe('the bulk bar', () => {
  const titles = [1, 2, 3].map((id) => ({ id, title_en: `T${id}`, status: 'aligned', custom_tags: [] }) as unknown as DramaSummary)
  const results: (string | null)[] = []
  const bar = () => createElement(SelectionBar, {
    selected: titles, items: titles, pc: 'pc' as never, phone: false, compact: false, exporter: idle as unknown as AdminJob,
    onClear: () => {}, onDone: () => {}, onChanged: () => {}, onDeleted: () => {}, onResult: (t: string | null) => { results.push(t) },
  })

  it('moves the rest, then asks about the private ones alone', async () => {
    api.bulkSetSeries
      .mockResolvedValueOnce({ updated: 1, results: [
        { drama_id: 1, ok: true }, { drama_id: 2, ok: false, error: 'confirm_share' }, { drama_id: 3, ok: false, error: 'confirm_share' },
      ] })
      .mockResolvedValueOnce({ updated: 2, results: [{ drama_id: 2, ok: true }, { drama_id: 3, ok: true }] })
    const page = await open(bar())
    await page.pick('7')
    await page.press('Confirm')
    expect(api.bulkSetSeries).toHaveBeenCalledWith([1, 2, 3], { series_id: 7 })
    expect(results.at(-1)).toBe('1 updated, 2 private and not moved.')
    expect(page.text()).toContain('2 of these titles are private. Adding them to a shared series lets everyone see them.')

    expect(page.canPress('Add and share')).toBe(false)   // a double click on Confirm must not answer it
    await page.press('Add and share')
    expect(api.bulkSetSeries).toHaveBeenLastCalledWith([2, 3], { series_id: 7, confirm_share: true })
    expect(results.at(-1)).toBe('Updated 2.')
    expect(page.text()).not.toContain('private')
  })
})
