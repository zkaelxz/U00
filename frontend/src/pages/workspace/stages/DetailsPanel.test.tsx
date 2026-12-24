// A save from the Details form never replaces text that changed elsewhere, and never shares a private title, without the
// person seeing it first; what they typed stays in the form either way.
import { afterAll, afterEach, beforeEach, expect, it, vi } from 'vitest'

import { ApiError } from '../../../api/client'
import type { DramaDetail } from '../../../api/types'
import { installFakeDom, propsOf, type FakeElement } from '../../../testDom'

const { doc } = installFakeDom()
const api = vi.hoisted(() => ({
  updateDramaMetadata: vi.fn(), setDramaSeries: vi.fn(), updateSourceConfig: vi.fn(), getDrama: vi.fn(),
}))
vi.mock('../../../api/library', async (orig) => ({
  ...(await orig<typeof import('../../../api/library')>()), updateDramaMetadata: api.updateDramaMetadata, setDramaSeries: api.setDramaSeries,
}))
vi.mock('../../../api/source', async (orig) => ({
  ...(await orig<typeof import('../../../api/source')>()), updateSourceConfig: api.updateSourceConfig,
}))
vi.mock('../../../api/client', async (orig) => {
  const real = await orig<typeof import('../../../api/client')>()
  return { ...real, api: { ...real.api, getDrama: api.getDrama } }
})
vi.mock('../../../api/series', async (orig) => ({
  ...(await orig<typeof import('../../../api/series')>()),
  listAllSeries: async () => ({ items: [{ id: 7, name: 'Saga' }, { id: 8, name: 'Other' }] }),
}))
const refreshSourceProgress = vi.hoisted(() => vi.fn())
vi.mock('../../../api/metadata', async (orig) => ({
  ...(await orig<typeof import('../../../api/metadata')>()), refreshSourceProgress,
}))
const kept = vi.hoisted(() => ({ values: null as Record<string, unknown> | null }))
vi.mock('../../../hooks/useStageDraft', async (orig) => {
  const real = await orig<typeof import('../../../hooks/useStageDraft')>()
  const save = (v: object) => { kept.values = v as Record<string, unknown> }
  const clear = () => { kept.values = null }
  return { ...real, useStageDraft: <T extends object>(_id: number, _stage: string, shape: T) => ({ draft: real.pickDraft(kept.values, shape), raw: kept.values, save, clear }) }
})
// The cards around the two forms load their own data.
const none = vi.hoisted(() => () => null)
vi.mock('./CreditsCoverPanel', () => ({ CreditsCover: none }))
vi.mock('./EpisodeSummaryGenerate', () => ({ EpisodeSummaryGenerate: none }))
vi.mock('./TopicChaptersPanel', () => ({ TopicChaptersPanel: none }))
vi.mock('./FillFromLink', () => ({ FillFromLink: none }))
vi.mock('./TitleRestructurePanel', () => ({ TitleRestructurePanel: none }))
vi.mock('./SourceModes', () => ({ ContentModeField: none }))

const { act, createElement } = await import('react')
const { createRoot } = await import('react-dom/client')
const { StageContext } = await import('../StageContext')
const { DetailsPanel } = await import('./DetailsPanel')

afterAll(() => vi.unstubAllGlobals())

const drama = {
  id: 1, title_en: 'Moon', title_zh: '', summary: 'First', author: 'Alex Example', custom_tags: [], media_type: 'audio_drama',
  source_language: 'zh', series_id: 8,
} as unknown as DramaDetail
const SHARE_QUESTION = 'This title is private. Adding it to a shared series lets everyone see it.'
const changed = (...fields: string[]) => new ApiError(409, { code: 'conflict', message: 'changed', details: { fields } })
const asksToShare = () => new ApiError(422, { code: 'invalid_input', message: SHARE_QUESTION, details: { reason: 'confirm_share' } })

let unmount = async () => {}
beforeEach(() => {
  kept.values = null
  for (const f of [api.updateDramaMetadata, api.setDramaSeries, api.updateSourceConfig, api.getDrama]) f.mockReset().mockResolvedValue(drama)
})
afterEach(async () => { await unmount() })

async function open(first: DramaDetail = drama) {
  const box = doc.body.appendChild(doc.createElement('div')) as FakeElement
  const root = createRoot(box as unknown as Element)
  unmount = async () => { await act(async () => root.unmount()); unmount = async () => {} }
  const refetchDrama = vi.fn()
  const show = (d: DramaDetail) => act(async () => root.render(
    createElement(StageContext.Provider, { value: { dramaId: 1, drama: d, refetchDrama, onJobDone: () => {}, simple: false } },
      createElement(DetailsPanel, { tab: 'details', onUnsaved: () => {}, fillIn: null })),
  ))
  await show(first)
  const labelled = (label: string) => {
    const found = box.find((e) => e.tagName === 'LABEL' && e.textContent === label)
    return box.find((e) => e.getAttribute('id') === (found?.getAttribute('for') ?? 'no such field'))!
  }
  const button = (text: string) => box.find((e) => e.tagName === 'BUTTON' && e.textContent === text)
  const form = (saveLabel: string) => box.find((e) => e.tagName === 'FORM' && e.textContent.includes(saveLabel))!
  return {
    show, refetchDrama,
    text: () => box.textContent,
    value: (label: string) => propsOf(labelled(label)).value,
    set: (label: string, value: string) => act(async () => { propsOf(labelled(label)).onChange({ target: { value } } as never) }),
    has: (text: string) => button(text) !== null,
    press: (text: string) => act(async () => { propsOf(button(text)).onClick() }),
    formText: (saveLabel: string) => form(saveLabel).textContent,
    save: (saveLabel = 'Save details') => act(async () => { propsOf(form(saveLabel)).onSubmit({ preventDefault() {} } as never) }),
  }
}

it('says which value it started from with every save', async () => {
  const page = await open()
  await page.set('Summary', 'Mine')
  await page.save()
  expect(api.updateDramaMetadata).toHaveBeenCalledWith(1, { summary: 'Mine', expected: { summary: 'First' } })
  expect(page.text()).toContain('Details saved.')
})

it('keeps the starting value when the title is read again under the edit', async () => {
  const page = await open()
  await page.set('Summary', 'Mine')
  await page.show({ ...drama, summary: 'Theirs', author: 'Blair Example' })
  await page.save()
  expect(api.updateDramaMetadata).toHaveBeenCalledWith(1, { summary: 'Mine', expected: { summary: 'First' } })
})

it('shows the newer text beside the typed one, and saving again replaces it', async () => {
  const page = await open()
  await page.set('Summary', 'Mine')
  api.updateDramaMetadata.mockRejectedValueOnce(changed('summary'))
  api.getDrama.mockResolvedValue({ ...drama, summary: 'Theirs' })
  await page.save()
  expect(page.value('Summary')).toBe('Mine')
  expect(page.text()).toContain('These details changed after you started editing.')
  expect(page.text()).toContain('Theirs')
  expect(page.text()).not.toContain('Details saved.')

  await page.save()
  expect(api.updateDramaMetadata).toHaveBeenLastCalledWith(1, { summary: 'Mine', expected: { summary: 'Theirs' } })
  expect(page.text()).toContain('Details saved.')
  expect(page.text()).not.toContain('These details changed after you started editing.')
})

it('answers beside the Save that was pressed, because the other form can be folded away', async () => {
  const page = await open()
  await page.set('Author', 'Blair Example')
  api.updateDramaMetadata.mockRejectedValueOnce(changed('author'))
  api.getDrama.mockResolvedValue({ ...drama, author: 'Casey Example' })
  await page.save('Save credits')
  expect(page.formText('Save credits')).toContain('These details changed after you started editing.')
  expect(page.formText('Save credits')).toContain('Casey Example')
  expect(page.formText('Save details')).not.toContain('These details changed after you started editing.')
  await page.save('Save credits')
  expect(page.formText('Save credits')).toContain('Details saved.')
  expect(page.formText('Save details')).not.toContain('Details saved.')
})

it('can take the newer text instead', async () => {
  const page = await open()
  await page.set('Summary', 'Mine')
  await page.set('English title', 'Moonlight')
  api.updateDramaMetadata.mockRejectedValueOnce(changed('summary'))
  api.getDrama.mockResolvedValue({ ...drama, summary: 'Theirs' })
  await page.save()
  await page.press('Use this instead')
  expect(page.value('Summary')).toBe('Theirs')
  expect(page.text()).not.toContain('These details changed after you started editing.')
  await page.save()
  expect(api.updateDramaMetadata).toHaveBeenLastCalledWith(1, { title_en: 'Moonlight', expected: { title_en: 'Moon' } })
})

it('stays refused while the newer text could not be read', async () => {
  const page = await open()
  await page.set('Summary', 'Mine')
  api.updateDramaMetadata.mockRejectedValueOnce(changed('summary'))
  api.getDrama.mockRejectedValueOnce(new Error('offline'))
  await page.save()
  expect(page.text()).toContain('the newer details could not load')
  expect(page.value('Summary')).toBe('Mine')
  await page.save()
  expect(api.updateDramaMetadata).toHaveBeenLastCalledWith(1, { summary: 'Mine', expected: { summary: 'First' } })
})

it('a draft kept from an earlier visit still names the value it started from', async () => {
  const first = await open()
  await first.set('Summary', 'Mine')
  await unmount()
  const page = await open({ ...drama, summary: 'Theirs' })
  expect(page.value('Summary')).toBe('Mine')
  await page.save()
  expect(api.updateDramaMetadata).toHaveBeenCalledWith(1, { summary: 'Mine', expected: { summary: 'First' } })
})

it('warns again when the form is left after a refusal and opened later', async () => {
  const first = await open()
  await first.set('Summary', 'Mine')
  api.updateDramaMetadata.mockRejectedValueOnce(changed('summary'))
  api.getDrama.mockResolvedValue({ ...drama, summary: 'Theirs' })
  await first.save()
  await unmount()

  const page = await open({ ...drama, summary: 'Theirs' })
  expect(page.value('Summary')).toBe('Mine')
  api.updateDramaMetadata.mockRejectedValueOnce(changed('summary'))
  await page.save()
  expect(api.updateDramaMetadata).toHaveBeenLastCalledWith(1, { summary: 'Mine', expected: { summary: 'First' } })
  expect(page.text()).toContain('Theirs')
  await page.save()
  expect(api.updateDramaMetadata).toHaveBeenLastCalledWith(1, { summary: 'Mine', expected: { summary: 'Theirs' } })
})

it('answers a site refresh in the Details form, where it was pressed, even after Save credits', async () => {
  refreshSourceProgress.mockResolvedValue({ outcome: 'unchanged' })
  const page = await open({ ...drama, media_type: 'manga', source_url: 'https://e.example/m', publication_status: 'completed' } as DramaDetail)
  await page.set('Author', 'Blair Example')
  await page.save('Save credits')
  await page.press('Refresh chapters and status from site')
  expect(page.formText('Save details')).toContain('Already matches the site.')
})

it('asks before a private title joins a shared series, saving nothing until then', async () => {
  const page = await open()
  await page.set('Summary', 'Mine')
  await page.set('Series', '7')
  await page.set('Source language', 'ja')
  api.updateDramaMetadata.mockRejectedValueOnce(asksToShare())
  await page.save()
  expect(page.text()).toContain(SHARE_QUESTION)
  expect(api.updateSourceConfig).not.toHaveBeenCalled()
  expect(api.setDramaSeries).not.toHaveBeenCalled()

  await page.press('Add and share')
  expect(api.updateDramaMetadata).toHaveBeenLastCalledWith(1, {
    summary: 'Mine', series_id: 7, expected: { summary: 'First', series_id: 8 }, confirm_share: true,
  })
  expect(api.updateSourceConfig).toHaveBeenCalledWith(1, { source_language: 'ja' })
  expect(page.text()).not.toContain(SHARE_QUESTION)
})

it('drops the question on Cancel and when another series is picked, and keeps the choice', async () => {
  const page = await open()
  api.setDramaSeries.mockRejectedValue(asksToShare())
  await page.set('Series', '7')
  await page.save()
  expect(api.setDramaSeries).toHaveBeenCalledWith(1, { series_id: 7, expected: { series_id: 8 } })
  await page.press('Cancel')
  expect(page.text()).not.toContain(SHARE_QUESTION)
  expect(page.value('Series')).toBe('7')
  await page.save()
  expect(page.text()).toContain(SHARE_QUESTION)
  await page.set('Series', '')
  expect(page.text()).not.toContain(SHARE_QUESTION)
  expect(api.setDramaSeries.mock.calls.every(([, body]) => !('confirm_share' in body))).toBe(true)
})
