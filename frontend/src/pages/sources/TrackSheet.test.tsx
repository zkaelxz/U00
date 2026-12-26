import type { ReactNode } from 'react'
import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { installFakeDom, propsOf, type FakeElement } from '../../testDom'

const { api } = vi.hoisted(() => ({
  api: { trackFails: false, saveFails: false, calls: [] as string[] },
}))
vi.mock('../../api/sourcesImport', () => ({
  trackSeries: vi.fn(async (source: string, id: string) => {
    api.calls.push('track')
    if (api.trackFails) {
      const { ApiError } = await import('../../api/client')
      throw new ApiError(409, { code: 'conflict', message: 'Track failed.' })
    }
    return [{ source, series_id: id, save_cbz: false }]
  }),
}))
vi.mock('../../api/sources', () => ({
  setTrackedAutoImport: vi.fn(async () => []),
  setTrackedSave: vi.fn(async () => {
    api.calls.push('save-cbz')
    if (api.saveFails) {
      const { ApiError } = await import('../../api/client')
      throw new ApiError(409, { code: 'conflict', message: 'Someone else saves this series as CBZ files.' })
    }
    return []
  }),
}))
// The real Sheet is a native <dialog>; here only whether its content is shown matters.
vi.mock('../../components/Sheet', () => ({
  Sheet: ({ open, children }: { open: boolean; children: ReactNode }) => (open ? <div data-sheet="">{children}</div> : null),
}))

const { doc } = installFakeDom()
const { act, createElement } = await import('react')
const { createRoot } = await import('react-dom/client')
const { TrackButton } = await import('./TrackSheet')

afterAll(() => vi.unstubAllGlobals())

let unmount = async () => {}
afterEach(() => unmount())
beforeEach(() => {
  api.trackFails = false
  api.saveFails = false
  api.calls.length = 0
})

async function mount(saveable: boolean) {
  const reported: unknown[][] = []
  const container = doc.body.appendChild(doc.createElement('div')) as FakeElement
  const root = createRoot(container as unknown as Element)
  unmount = async () => { await act(async () => root.unmount()) }
  await act(async () => root.render(createElement(TrackButton, {
    source: 'alpha', seriesId: 's1', dramaId: null, title: 'Iron Lotus', saveable, onTracked: (list) => reported.push(list),
  })))
  const find = (test: (e: FakeElement) => boolean) => container.find(test)
  const button = (text: string) => find((e) => e.tagName === 'BUTTON' && e.textContent === text)
  const press = async (text: string) => { await act(async () => propsOf(button(text)).onClick()) }
  const sheetOpen = () => !!find((e) => e.getAttribute('data-sheet') === '')
  const pickSave = async () => {
    const radio = find((e) => e.tagName === 'INPUT' && (e.parentNode as FakeElement | null)?.textContent?.startsWith('Save as a file') === true)
    await act(async () => propsOf(radio).onChange())
  }
  return { container, reported, button, press, sheetOpen, pickSave }
}

describe('Track button and its sheet', () => {
  it('on a site without pages there is nothing to choose: Track tracks at once', async () => {
    const t = await mount(false)
    await t.press('♡ Track')
    expect(api.calls).toEqual(['track'])
    expect(t.sheetOpen()).toBe(false)
    expect(t.reported).toEqual([[{ source: 'alpha', series_id: 's1', save_cbz: false }]])
  })

  it('a failed track keeps the sheet open with the error, and reports nothing', async () => {
    api.trackFails = true
    const t = await mount(true)
    await t.press('♡ Track')
    expect(t.sheetOpen()).toBe(true)
    await t.press('Track')
    expect(t.sheetOpen()).toBe(true)
    expect(t.container.textContent).toContain('Track failed')
    expect(t.button('Track')).not.toBeNull()
    expect(t.reported).toEqual([])
  })

  it('tracked but Save as a file refused: says it is tracked, and reports the series once the sheet is closed', async () => {
    api.saveFails = true
    const t = await mount(true)
    await t.press('♡ Track')
    await t.pickSave()
    await t.press('Track')
    expect(api.calls).toEqual(['track', 'save-cbz'])
    expect(t.sheetOpen()).toBe(true)
    expect(t.container.textContent).toContain('Tracked.')
    expect(t.container.textContent).toContain('Someone else saves this series as CBZ files')
    expect(t.reported).toEqual([])
    await t.press('Done')
    expect(t.sheetOpen()).toBe(false)
    expect(t.reported).toEqual([[{ source: 'alpha', series_id: 's1', save_cbz: false }]])
  })

  it('Cancel closes the sheet without tracking', async () => {
    const t = await mount(true)
    await t.press('♡ Track')
    await t.press('Cancel')
    expect(t.sheetOpen()).toBe(false)
    expect(api.calls).toEqual([])
  })
})
