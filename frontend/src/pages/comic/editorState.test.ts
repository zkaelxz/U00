import { describe, expect, it, vi } from 'vitest'

import { ApiError } from '../../api/client'
import type { ScanlatePageDetail, ScanlateRegion } from '../../types/scanlate'
import {
  applyDrafts,
  applyEdit,
  brushBox,
  changedFields,
  createBox,
  deleteBox,
  draftDirty,
  draftFields,
  draftOf,
  draftValid,
  eraseStrokes,
  parseSize,
  renderWhenFree,
  saveThenRedo,
  undoEdit,
  type EditorApi,
  type EditorState,
  pictureStatus,
} from './editorState'
import { draftFor, forgetSent, typeInto, unappliedIn, type Typed } from './useBoxDrafts'

const region = (over: Partial<ScanlateRegion> = {}): ScanlateRegion => ({
  id: 5, idx: 0, x: 10, y: 20, w: 100, h: 50, source_text: '原文', translated_text: 'Hello',
  font_size: 18, font_category: 'regular', kind: 'bubble', text_color: null, include_sfx: false, language: null, orientation: null, skip: false, locked: false, align: null, outline: null, line_spacing: null, tilt: null, effects: null, ...over,
})
const detail = (over: Partial<ScanlatePageDetail> = {}): ScanlatePageDetail => ({
  id: 1, drama_id: 7, ordinal: 1, width: 800, height: 1200, rev: 3, undo_depth: 0, has_rendered: false, render_started: null,
  regions: [region()], run_notes: [], ...over,
})
const conflict = (reason: string) => new ApiError(409, { code: 'conflict', message: 'Changed.', details: { reason, rev: 9 } }, 'PATCH')

function fakeApi(over: Partial<EditorApi> = {}): EditorApi {
  return {
    page: vi.fn(async () => detail({ rev: 9 })),
    editRegion: vi.fn(async () => detail({ rev: 4, undo_depth: 1 })),
    createRegion: vi.fn(async () => detail({ rev: 4, undo_depth: 1, regions: [region(), region({ id: 6, idx: 1 })] })),
    deleteRegion: vi.fn(async () => detail({ rev: 4, undo_depth: 1, regions: [] })),
    undo: vi.fn(async () => detail({ rev: 5 })),
    erase: vi.fn(async () => detail({ rev: 4, undo_depth: 1 })),
    redoRegion: vi.fn(async () => detail({ rev: 5, undo_depth: 2, regions: [region(), region({ id: 6, idx: 1, translated_text: 'Who?' })] })),
    ...over,
  }
}
const start: EditorState = { page: detail(), error: null }

describe('applyEdit', () => {
  it('sends one PATCH with the rev and the old values of what changed', async () => {
    const api = fakeApi()
    const next = await applyEdit(start, api, 5, { translated_text: 'Hi', x: 10, font_size: 20 })
    expect(api.editRegion).toHaveBeenCalledTimes(1)
    expect(api.editRegion).toHaveBeenCalledWith(5, {
      expected_rev: 3,
      expected: { translated_text: 'Hello', font_size: 18 },
      changes: { translated_text: 'Hi', font_size: 20 },
    })
    expect(next.page?.rev).toBe(4)
    expect(next.error).toBeNull()
  })

  it('sends nothing when no field differs', async () => {
    const api = fakeApi()
    const next = await applyEdit(start, api, 5, { translated_text: 'Hello', x: 10 })
    expect(api.editRegion).not.toHaveBeenCalled()
    expect(next.page).toBe(start.page)
  })

  it('uses the rev of the latest response for the next write', async () => {
    const api = fakeApi()
    const once = await applyEdit(start, api, 5, { x: 11 })
    await applyEdit(once, api, 5, { x: 12 })
    expect(vi.mocked(api.editRegion).mock.calls.map((c) => c[1].expected_rev)).toEqual([3, 4])
  })

  it.each(['stale', 'history_changed'])('on 409 %s reloads the page and keeps the error', async (reason) => {
    const err = conflict(reason)
    const api = fakeApi({ editRegion: vi.fn(async () => { throw err }) })
    const next = await applyEdit(start, api, 5, { x: 11 })
    expect(api.page).toHaveBeenCalledTimes(1)
    expect(next.page?.rev).toBe(9)
    expect(next.error).toBe(err)
  })

  it('keeps the old page and the error when the reload fails too', async () => {
    const err = conflict('stale')
    const api = fakeApi({ editRegion: vi.fn(async () => { throw err }), page: vi.fn(async () => { throw new Error('down') }) })
    const next = await applyEdit(start, api, 5, { x: 11 })
    expect(next.page).toBe(start.page)
    expect(next.error).toBe(err)
  })

  it('does not reload on another failure', async () => {
    const err = new ApiError(500, { code: 'internal', message: 'No.' }, 'PATCH')
    const api = fakeApi({ editRegion: vi.fn(async () => { throw err }) })
    const next = await applyEdit(start, api, 5, { x: 11 })
    expect(api.page).not.toHaveBeenCalled()
    expect(next).toEqual({ page: start.page, error: err })
  })

  it('ignores a box that is not on the page', async () => {
    const api = fakeApi()
    expect(await applyEdit(start, api, 99, { x: 1 })).toBe(start)
    expect(api.editRegion).not.toHaveBeenCalled()
  })
})

describe('brushBox', () => {
  const drawn = { x: 5, y: 6, w: 70, h: 40 }
  it('creates the box, then reads it with the rev the create returned', async () => {
    const api = fakeApi()
    const next = await brushBox(start, api, drawn)
    expect(api.createRegion).toHaveBeenCalledWith(drawn, 3)
    expect(api.redoRegion).toHaveBeenCalledWith(6, 4, 'both')
    expect(next.page?.regions.at(-1)?.translated_text).toBe('Who?')
    expect(next.error).toBeNull()
  })
  it('keeps the created box and the error when the read fails', async () => {
    const err = new ApiError(503, { code: 'dependency_unavailable', message: 'No text.' }, 'POST')
    const api = fakeApi({ redoRegion: vi.fn(async () => { throw err }) })
    const next = await brushBox(start, api, drawn)
    expect(api.page).not.toHaveBeenCalled()
    expect(next.page?.regions.at(-1)?.id).toBe(6)
    expect(next.error).toBe(err)
  })
  it('does not read when the create failed', async () => {
    const err = new ApiError(500, { code: 'internal', message: 'No.' }, 'POST')
    const api = fakeApi({ createRegion: vi.fn(async () => { throw err }) })
    const next = await brushBox(start, api, drawn)
    expect(api.redoRegion).not.toHaveBeenCalled()
    expect(next.error).toBe(err)
  })
  it('on 409 from the read reloads the page', async () => {
    const err = conflict('stale')
    const api = fakeApi({ redoRegion: vi.fn(async () => { throw err }) })
    const next = await brushBox(start, api, drawn)
    expect(next).toEqual({ page: detail({ rev: 9 }), error: err })
  })
})

describe('createBox', () => {
  const drawn = { x: 5, y: 6, w: 70, h: 40 }
  it('sends one POST with the rev and the rectangle, and the box is the last region', async () => {
    const api = fakeApi()
    const next = await createBox(start, api, drawn)
    expect(api.createRegion).toHaveBeenCalledTimes(1)
    expect(api.createRegion).toHaveBeenCalledWith(drawn, 3)
    expect(next.page?.regions.at(-1)?.id).toBe(6)
    expect(next.error).toBeNull()
  })
  it('uses the rev of the latest response, across a draw and a delete', async () => {
    const api = fakeApi()
    const drew = await createBox(start, api, drawn)
    await deleteBox(drew, api, 6)
    expect(vi.mocked(api.createRegion).mock.calls[0][1]).toBe(3)
    expect(vi.mocked(api.deleteRegion).mock.calls[0]).toEqual([6, 4])
  })
  it('on 409 reloads the page and keeps the error', async () => {
    const err = conflict('stale')
    const api = fakeApi({ createRegion: vi.fn(async () => { throw err }) })
    const next = await createBox(start, api, drawn)
    expect(api.page).toHaveBeenCalledTimes(1)
    expect(next).toEqual({ page: detail({ rev: 9 }), error: err })
  })
  it('keeps the page and shows a 422 without reloading', async () => {
    const err = new ApiError(422, { code: 'validation_error', message: 'A page holds at most 200 text boxes.' }, 'POST')
    const api = fakeApi({ createRegion: vi.fn(async () => { throw err }) })
    const next = await createBox(start, api, drawn)
    expect(api.page).not.toHaveBeenCalled()
    expect(next).toEqual({ page: start.page, error: err })
  })
})

describe('deleteBox', () => {
  it('sends one DELETE with the rev', async () => {
    const api = fakeApi()
    const next = await deleteBox(start, api, 5)
    expect(api.deleteRegion).toHaveBeenCalledTimes(1)
    expect(api.deleteRegion).toHaveBeenCalledWith(5, 3)
    expect(next.page?.regions).toEqual([])
  })
  it('sends nothing for a box that is not on the page', async () => {
    const api = fakeApi()
    expect(await deleteBox(start, api, 99)).toBe(start)
    expect(api.deleteRegion).not.toHaveBeenCalled()
  })
  it('on 409 reloads the page and keeps the error', async () => {
    const err = conflict('stale')
    const api = fakeApi({ deleteRegion: vi.fn(async () => { throw err }) })
    const next = await deleteBox(start, api, 5)
    expect(api.page).toHaveBeenCalledTimes(1)
    expect(next.page?.rev).toBe(9)
    expect(next.error).toBe(err)
  })
})

describe('undoEdit', () => {
  it('sends the current rev and takes the new one', async () => {
    const api = fakeApi()
    const next = await undoEdit({ page: detail({ rev: 4, undo_depth: 1 }), error: null }, api)
    expect(api.undo).toHaveBeenCalledWith(4)
    expect(next.page?.rev).toBe(5)
  })

  it.each(['history_changed', 'nothing_to_undo'])('on 409 %s reloads and shows the error', async (reason) => {
    const err = conflict(reason)
    const api = fakeApi({ undo: vi.fn(async () => { throw err }) })
    const next = await undoEdit(start, api)
    expect(api.page).toHaveBeenCalledTimes(1)
    expect(next.page?.rev).toBe(9)
    expect(next.error).toBe(err)
  })
})

describe('saveThenRedo', () => {
  const fixed = { source_text: '新原文', translated_text: 'Hello' }
  it('saves the corrected original, then redoes with the rev the save returned', async () => {
    const api = fakeApi()
    const next = await saveThenRedo(start, api, 5, fixed, 'translate')
    expect(api.editRegion).toHaveBeenCalledWith(5, { expected_rev: 3, expected: { source_text: '原文' }, changes: { source_text: '新原文' } })
    expect(api.redoRegion).toHaveBeenCalledWith(5, 4, 'translate')
    expect(next.error).toBeNull()
  })
  it('leaves typed English out of the save, so no fix is filed', async () => {
    const api = fakeApi()
    await saveThenRedo(start, api, 5, { source_text: '新原文', translated_text: 'Typed' }, 'translate')
    expect(api.editRegion).toHaveBeenCalledWith(5, { expected_rev: 3, expected: { source_text: '原文' }, changes: { source_text: '新原文' } })
    expect(api.redoRegion).toHaveBeenCalledWith(5, 4, 'translate')
  })
  it('does not redo when the save failed', async () => {
    const err = new ApiError(500, { code: 'internal', message: 'No.' }, 'PATCH')
    const api = fakeApi({ editRegion: vi.fn(async () => { throw err }) })
    const next = await saveThenRedo(start, api, 5, fixed, 'translate')
    expect(api.redoRegion).not.toHaveBeenCalled()
    expect(next.error).toBe(err)
  })
  it('reloads the page when the redo is refused as stale', async () => {
    const api = fakeApi({ redoRegion: vi.fn(async () => { throw conflict('stale') }) })
    const next = await saveThenRedo(start, api, 5, fixed, 'both')
    expect(api.page).toHaveBeenCalledTimes(1)
    expect(next.page?.rev).toBe(9)
    expect(next.error).toBeInstanceOf(ApiError)
  })
})

describe('draftDirty', () => {
  const r = region()
  it('is false for an untouched draft', () => expect(draftDirty(r, draftOf(r))).toBe(false))
  it('is true once the English, the original or the font differs', () => {
    expect(draftDirty(r, { ...draftOf(r), text: 'Hi' })).toBe(true)
    expect(draftDirty(r, { ...draftOf(r), source: '新原文' })).toBe(true)
    expect(draftDirty(r, { ...draftOf(r), fontCategory: 'bold' })).toBe(true)
  })
})

describe('renderWhenFree', () => {
  const started = { job_id: 'scanlate_7' } as never
  const busy = () => new ApiError(409, { code: 'conflict', message: 'Busy.' }, 'POST')
  const opts = { tries: 3, waitMs: 1000 }
  it('returns the job on the first success', async () => {
    const render = vi.fn(async () => started)
    expect(await renderWhenFree(render, opts)).toBe(started)
    expect(render).toHaveBeenCalledTimes(1)
  })
  it('tries again after a 409 and then succeeds', async () => {
    vi.useFakeTimers()
    const render = vi.fn().mockRejectedValueOnce(busy()).mockResolvedValueOnce(started)
    const result = renderWhenFree(render, opts)
    await vi.advanceTimersByTimeAsync(1000)
    expect(await result).toBe(started)
    expect(render).toHaveBeenCalledTimes(2)
    vi.useRealTimers()
  })
  it('gives up with the last 409 after its tries', async () => {
    vi.useFakeTimers()
    const err = busy()
    const render = vi.fn().mockRejectedValue(err)
    const result = renderWhenFree(render, opts)
    await vi.advanceTimersByTimeAsync(5000)
    expect(await result).toEqual({ error: err })
    expect(render).toHaveBeenCalledTimes(3)
    vi.useRealTimers()
  })
  it('returns any other error at once', async () => {
    const err = new ApiError(500, { code: 'internal', message: 'No.' }, 'POST')
    const render = vi.fn().mockRejectedValue(err)
    expect(await renderWhenFree(render, opts)).toEqual({ error: err })
    expect(render).toHaveBeenCalledTimes(1)
  })
})

describe('draft', () => {
  it('carries the original through the draft', () => {
    const r = region()
    expect(draftOf(r).source).toBe('原文')
    expect(changedFields(r, draftFields({ ...draftOf(r), source: '新原文' }))).toEqual({ source_text: '新原文' })
    expect(draftValid({ ...draftOf(r), source: 'a'.repeat(2001) })).toBe(false)
  })
  it('turns the form back into only the changed fields', () => {
    const r = region()
    const d = { ...draftOf(r), text: 'Hi', color: '#b3261e' }
    expect(changedFields(r, draftFields(d))).toEqual({ translated_text: 'Hi', text_color: '#b3261e' })
  })
  it('sends the lock alone when only the lock changed', () => {
    const r = region()
    expect(changedFields(r, draftFields({ ...draftOf(r), locked: true }))).toEqual({ locked: true })
  })
  it('sends only the switch when a box left as drawn is turned back on', () => {
    const r = region({ skip: true })
    expect(changedFields(r, draftFields({ ...draftOf(r), skip: false }))).toEqual({ skip: false })
  })
  it('sends the look fields and puts the automatic ones back with null', () => {
    const r = region({ align: 'left', line_spacing: 1.2 })
    const d = { ...draftOf(r), align: null, outline: 'on', spacing: '' }
    expect(changedFields(r, draftFields(d))).toEqual({ align: null, outline: 'on', line_spacing: null })
    expect(draftValid({ ...draftOf(r), spacing: '3' })).toBe(false)
    expect(draftValid({ ...draftOf(r), spacing: '1.1' })).toBe(true)
  })
  it('sends a tilt, 0 included, and puts the automatic one back with null', () => {
    const r = region({ tilt: 12 })
    expect(changedFields(r, draftFields({ ...draftOf(r), tilt: '0' }))).toEqual({ tilt: 0 })
    expect(changedFields(r, draftFields({ ...draftOf(r), tilt: '' }))).toEqual({ tilt: null })
    expect(draftValid({ ...draftOf(r), tilt: '60' })).toBe(false)
    expect(draftValid({ ...draftOf(r), tilt: '-30' })).toBe(true)
  })
  it('sends effects only when they differ, and null puts plain lettering back', () => {
    const r = region()
    expect(changedFields(r, draftFields(draftOf(r)))).toEqual({})
    const set = { ...draftOf(r), shadow: true, gradient: '#ff0000', stretchX: '1.5' }
    expect(changedFields(r, draftFields(set))).toEqual({ effects: { shadow: true, gradient: '#ff0000', stretch_x: 1.5, stretch_y: null } })
    const had = region({ effects: { shadow: true, gradient: null, stretch_x: null, stretch_y: null } })
    expect(changedFields(had, draftFields(draftOf(had)))).toEqual({})
    expect(changedFields(had, draftFields({ ...draftOf(had), shadow: false }))).toEqual({ effects: null })
  })
  it('treats a stretch of 1 as none and refuses one out of range', () => {
    const r = region()
    expect(changedFields(r, draftFields({ ...draftOf(r), stretchX: '1' }))).toEqual({})
    expect(draftValid({ ...draftOf(r), stretchY: '3' })).toBe(false)
    expect(draftValid({ ...draftOf(r), stretchY: '0.8' })).toBe(true)
  })
  it('sends a kind change alone, with the kind the editor saw', async () => {
    const api = fakeApi()
    const r = region()
    await applyEdit(start, api, 5, draftFields({ ...draftOf(r), kind: 'sfx' }))
    expect(api.editRegion).toHaveBeenCalledTimes(1)
    expect(api.editRegion).toHaveBeenCalledWith(5, { expected_rev: 3, expected: { kind: 'bubble' }, changes: { kind: 'sfx' } })
  })
  it('checks size and length against the server limits', () => {
    expect(parseSize('6')).toBe(6)
    expect(parseSize('200')).toBe(200)
    for (const bad of ['5', '201', '', '1.5', 'abc', '-7']) expect(parseSize(bad)).toBeNull()
    const ok = draftOf(region())
    expect(draftValid(ok)).toBe(true)
    expect(draftValid({ ...ok, text: 'a'.repeat(2001) })).toBe(false)
    expect(draftValid({ ...ok, text: 'a'.repeat(2000) })).toBe(true)
    expect(draftValid({ ...ok, size: '5' })).toBe(false)
  })
})

describe('pictureStatus', () => {
  const quiet = { failed: false, drawing: false, message: '', undrawn: false }

  it('says whether the picture holds the latest edits', () => {
    expect(pictureStatus(quiet)).toEqual({ kind: 'current' })
    expect(pictureStatus({ ...quiet, undrawn: true })).toEqual({ kind: 'undrawn' })
  })

  it('puts a failure before the running job, and the running job before undrawn edits', () => {
    const busy = { ...quiet, drawing: true, message: 'Page 1 of 1', undrawn: true }
    expect(pictureStatus(busy)).toEqual({ kind: 'drawing', message: 'Page 1 of 1' })
    expect(pictureStatus({ ...busy, failed: true })).toEqual({ kind: 'failed' })
  })
})

describe('eraseStrokes', () => {
  const strokes = [{ r: 12, p: [[1, 2], [3, 4]] }]
  it('sends the strokes with the rev of the last response', async () => {
    const api = fakeApi()
    const next = await eraseStrokes(start, api, strokes)
    expect(api.erase).toHaveBeenCalledWith(strokes, 3)
    expect(next).toEqual({ page: detail({ rev: 4, undo_depth: 1 }), error: null })
  })
  it('sends nothing for no strokes', async () => {
    const api = fakeApi()
    expect(await eraseStrokes(start, api, [])).toBe(start)
    expect(api.erase).not.toHaveBeenCalled()
  })
  it('reloads the page after a 409 and keeps the error', async () => {
    const api = fakeApi({ erase: vi.fn(async () => { throw conflict('stale') }) })
    const next = await eraseStrokes(start, api, strokes)
    expect(api.page).toHaveBeenCalled()
    expect(next.page?.rev).toBe(9)
    expect(next.error).toBeInstanceOf(ApiError)
  })
})

describe('text typed in a box', () => {
  const none: Typed = new Map()
  const box = region()
  const typed = typeInto(none, box, { text: 'Typed' })

  it('stays when the page moves on, while the fields not touched follow the page', () => {
    const moved = region({ x: 60, source_text: '新原文', font_size: 30 })
    expect(draftFor(typed, moved)).toEqual({ ...draftOf(moved), text: 'Typed' })
    expect(unappliedIn(typed, [region({ id: 4 }), moved])).toEqual([{ id: 5, number: 2, draft: draftFor(typed, moved) }])
  })
  it('put back by hand counts as untouched, so an Undo or a redo shows in the box', () => {
    const back = typeInto(typed, box, { text: 'Hello' })
    expect(draftFor(back, region({ translated_text: 'Who?' })).text).toBe('Who?')
  })
  it('is forgotten once sent, except what was typed while it was on its way', () => {
    const sent = { id: 5, draft: draftFor(typed, box) }
    const saved = region({ translated_text: 'Typed' })
    expect(unappliedIn(forgetSent(typed, sent), [saved])).toEqual([])
    const typedOn = typeInto(typed, box, { text: 'Typed on' })
    expect(unappliedIn(forgetSent(typedOn, sent), [saved]).map((b) => b.draft.text)).toEqual(['Typed on'])
  })
  it('is not what an untouched box holds, even one stored with a size the form refuses', () => {
    expect(unappliedIn(none, [region({ font_size: 900 })])).toEqual([])
  })
})

describe('applyDrafts', () => {
  const regions = [region(), region({ id: 6, idx: 1 }), region({ id: 7, idx: 2 })]
  const before: EditorState = { page: detail({ regions }), error: new Error('older') }
  const edits = regions.map((r) => ({ id: r.id, draft: { ...draftOf(r), text: `Typed ${r.id}` } }))

  it('saves each box with the rev the last answer carried', async () => {
    const editRegion = vi.fn<EditorApi['editRegion']>(async (_id, edit) => detail({ regions, rev: edit.expected_rev + 1 }))
    const next = await applyDrafts(before, fakeApi({ editRegion }), edits)
    expect(editRegion.mock.calls.map(([id, edit]) => [id, edit.expected_rev])).toEqual([[5, 3], [6, 4], [7, 5]])
    expect([next.page?.rev, next.error, next.saved]).toEqual([6, null, edits])
  })
  it('stops at the first refusal and says which boxes were saved', async () => {
    const refusal = conflict('stale')
    const editRegion = vi.fn<EditorApi['editRegion']>(async () => detail({ regions, rev: 4 }))
    editRegion.mockResolvedValueOnce(detail({ regions, rev: 4 })).mockRejectedValueOnce(refusal)
    const next = await applyDrafts(before, fakeApi({ editRegion }), edits)
    expect(editRegion).toHaveBeenCalledTimes(2)
    expect([next.page?.rev, next.error, next.saved]).toEqual([9, refusal, [edits[0]]])
  })
})
