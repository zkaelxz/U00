import { describe, expect, it, vi } from 'vitest'

import { ApiError } from './client'
import { addVoiceBankEntry, editVoiceBankDetails, replaceVoiceBankClip, setVoiceBankPrivate, createDrama, deleteDrama, getStats, openDramaFolder, openExportVideoFolder, searchLines } from './library'

function reply(status: number, body: unknown) {
  const mock = vi.fn().mockImplementation(async () => new Response(JSON.stringify(body), { status }))
  return { mock, f: mock as unknown as typeof fetch }
}

describe('library api', () => {
  it('edits voice details as json and replaces a clip as a form', async () => {
    const a = reply(200, { id: 3, name: 'V', clip_available: true })
    await editVoiceBankDetails(3, { notes: 'n', ref_text: 't', language: 'ja' }, a.f)
    expect(a.mock.mock.calls[0][0]).toBe('/api/library/voice-bank/3/details')
    expect(JSON.parse(a.mock.mock.calls[0][1].body)).toEqual({ notes: 'n', ref_text: 't', language: 'ja' })
    const b = reply(200, { id: 3, name: 'V', clip_available: true })
    await replaceVoiceBankClip(3, new File(['x'], 'n.wav'), b.f)
    expect(b.mock.mock.calls[0][0]).toBe('/api/library/voice-bank/3/clip')
    expect(b.mock.mock.calls[0][1].body).toBeInstanceOf(FormData)
  })

  it('sets a voice private as json', async () => {
    const { mock, f } = reply(200, { id: 3, name: 'V', clip_available: true, is_private: true })
    await setVoiceBankPrivate(3, true, f)
    expect(mock.mock.calls[0][0]).toBe('/api/library/voice-bank/3/private')
    expect(JSON.parse(mock.mock.calls[0][1].body)).toEqual({ private: true })
  })

  it('uploads a voice as a form and leaves blank optional fields out', async () => {
    const { mock, f } = reply(200, { id: 1, name: 'Narrator', clip_available: true })
    await addVoiceBankEntry({ name: 'Narrator', file: new File(['x'], 'v.wav'), ref_text: ' ', language: 'ja' }, f)
    const [url, init] = mock.mock.calls[0]
    expect(url).toBe('/api/library/voice-bank')
    const form = init.body as FormData
    expect(form.get('name')).toBe('Narrator')
    expect(form.get('language')).toBe('ja')
    expect(form.has('ref_text')).toBe(false)
    expect((form.get('file') as File).name).toBe('v.wav')
  })

  it('encodes the search query', async () => {
    const { mock, f } = reply(200, { count: 0, items: [] })
    await searchLines('a b&c', f)
    expect(mock.mock.calls[0][0]).toBe('/api/library/search?q=a%20b%26c')
  })

  it('deletes with both confirmation params', async () => {
    const { mock, f } = reply(200, { deleted: true, drama_id: 4 })
    await deleteDrama(4, f)
    const [url, init] = mock.mock.calls[0]
    expect(url).toBe('/api/dramas/4?confirm=true&confirm_text=DELETE')
    expect(init.method).toBe('DELETE')
  })

  it('opens a title folder by id only, as a PC-only call', async () => {
    const { mock, f } = reply(200, { opened: true })
    expect(await openDramaFolder(7, f)).toEqual({ opened: true })
    const [url, init] = mock.mock.calls[0]
    expect(url).toBe('/api/dramas/7/folder/open')
    expect(init.method).toBe('POST')
    expect(new Headers(init.headers).get('X-Baihe-Local')).toBe('1')
    expect(JSON.parse(init.body)).toEqual({})
  })

  it('opens the exported video folder by naming the export, never a path', async () => {
    const { mock, f } = reply(200, { opened: true })
    expect(await openExportVideoFolder(7, f)).toEqual({ opened: true })
    const [url, init] = mock.mock.calls[0]
    expect(url).toBe('/api/dramas/7/folder/open')
    expect(new Headers(init.headers).get('X-Baihe-Local')).toBe('1')
    expect(JSON.parse(init.body)).toEqual({ export: 'export_video' })
  })

  it('posts the create body as JSON', async () => {
    const { mock, f } = reply(201, { id: 9 })
    await createDrama({ source_language: 'ja', title_en: 'X' }, f)
    const [, init] = mock.mock.calls[0]
    expect(init.method).toBe('POST')
    expect(JSON.parse(init.body)).toEqual({ source_language: 'ja', title_en: 'X' })
  })

  it('returns the leftover-files warning from a delete', async () => {
    const { f } = reply(200, { deleted: true, drama_id: 4, warning: 'Some files could not be removed.' })
    const r = await deleteDrama(4, f)
    expect(r.warning).toBe('Some files could not be removed.')
  })

  it('returns the preset defaults from a create', async () => {
    const preset_defaults = {
      style_preset: 'wuxia', locale: 'en-GB', default_female_pronouns: true, include_genre_notes: false,
    }
    const { f } = reply(201, { id: 9, preset_defaults })
    const d = await createDrama({ source_language: 'zh', title_en: 'X', preset_id: 1 }, f)
    expect(d.id).toBe(9)
    expect(d.preset_defaults).toEqual(preset_defaults)
  })

  it('surfaces a 409 as ApiError', async () => {
    const { f } = reply(409, { error: { code: 'conflict', message: 'job running' } })
    await expect(deleteDrama(1, f)).rejects.toMatchObject({ status: 409 })
    await expect(getStats(f)).rejects.toBeInstanceOf(ApiError)
  })
})
