// The comic editor's write flow, free of React so it is unit-tested: every
// write carries the page rev from the last response, and a refused write
// reloads the page so the next one starts from what the server holds.

import { hasStatus } from '../../api/client'
import {
  MAX_FONT_SIZE,
  MAX_REGION_TEXT_CHARS,
  MIN_FONT_SIZE,
  type ScanlateEraseStroke,
  type ScanlateJobStarted,
  type ScanlatePageDetail,
  type ScanlateRegion,
  type ScanlateRegionEdit,
  type ScanlateRegionFields,
} from '../../types/scanlate'
import type { Box } from './editorGeometry'

export interface EditorApi {
  page: () => Promise<ScanlatePageDetail>
  editRegion: (regionId: number, edit: ScanlateRegionEdit) => Promise<ScanlatePageDetail>
  createRegion: (box: Box, expectedRev: number) => Promise<ScanlatePageDetail>
  deleteRegion: (regionId: number, expectedRev: number) => Promise<ScanlatePageDetail>
  undo: (expectedRev: number) => Promise<ScanlatePageDetail>
  erase: (strokes: ScanlateEraseStroke[], expectedRev: number) => Promise<ScanlatePageDetail>
  redoRegion: (regionId: number, expectedRev: number, mode: 'both' | 'translate') => Promise<ScanlatePageDetail>
}

export interface EditorState {
  page: ScanlatePageDetail | null
  error: unknown
}

const FIELDS = ['translated_text', 'source_text', 'x', 'y', 'w', 'h', 'font_size', 'font_category', 'kind', 'text_color', 'locked', 'skip', 'align', 'outline', 'line_spacing', 'tilt', 'effects'] as const

type Effects = ScanlateRegion['effects'] | undefined

/** Effects compared by what they set: a stretch of 1 and a shadow of false are no effect. */
function sameEffects(a: Effects, b: Effects): boolean {
  const flat = (e: Effects) => JSON.stringify([!!e?.shadow, e?.gradient?.toLowerCase() ?? null, e?.stretch_x ?? null, e?.stretch_y ?? null])
  return flat(a) === flat(b)
}

/** Only the fields that differ from the box as the editor last saw it. */
export function changedFields(region: ScanlateRegion, next: ScanlateRegionFields): ScanlateRegionFields {
  const out: Record<string, unknown> = {}
  for (const k of FIELDS) {
    if (!(k in next)) continue
    const same = k === 'effects' ? sameEffects(region.effects, next.effects) : next[k] === region[k]
    if (!same) out[k] = next[k]
  }
  return out as ScanlateRegionFields
}

async function reloaded(api: EditorApi, error: unknown, fallback: ScanlatePageDetail | null): Promise<EditorState> {
  // A refusal means the page moved on; showing the old boxes would invite the same refusal again.
  try {
    return { page: await api.page(), error }
  } catch {
    return { page: fallback, error }
  }
}

/** One PATCH for the box, or none when nothing differs. */
export async function applyEdit(
  state: EditorState,
  api: EditorApi,
  regionId: number,
  next: ScanlateRegionFields,
): Promise<EditorState> {
  const page = state.page
  const region = page?.regions.find((r) => r.id === regionId)
  if (!page || !region) return state
  const changes = changedFields(region, next)
  const keys = Object.keys(changes) as (keyof ScanlateRegionFields)[]
  if (keys.length === 0) return { ...state, error: null }
  const expected: Record<string, unknown> = {}
  for (const k of keys) expected[k] = region[k]
  try {
    const updated = await api.editRegion(regionId, { expected_rev: page.rev, expected: expected as ScanlateRegionFields, changes })
    return { page: updated, error: null }
  } catch (e) {
    return hasStatus(e, 409) ? reloaded(api, e, page) : { page, error: e }
  }
}

/** One POST for a drawn box; the server appends it, so it is the last region of the answer. */
export async function createBox(state: EditorState, api: EditorApi, box: Box): Promise<EditorState> {
  const page = state.page
  if (!page) return state
  try {
    return { page: await api.createRegion(box, page.rev), error: null }
  } catch (e) {
    return hasStatus(e, 409) ? reloaded(api, e, page) : { page, error: e }
  }
}

/**
 * Brush: the drawn box is created, then read and translated from the page's pixels. Two writes,
 * so a failed read leaves the empty box in place (with the error) rather than losing the drag.
 */
export async function brushBox(state: EditorState, api: EditorApi, box: Box): Promise<EditorState> {
  const created = await createBox(state, api, box)
  const page = created.page
  if (created.error || !page || page.regions.length <= (state.page?.regions.length ?? 0)) return created
  const added = page.regions[page.regions.length - 1]
  try {
    return { page: await api.redoRegion(added.id, page.rev, 'both'), error: null }
  } catch (e) {
    return hasStatus(e, 409) ? reloaded(api, e, page) : { page, error: e }
  }
}

/** One redo of the box: 'both' reads its pixels again, 'translate' translates its stored original. */
export async function redoBox(state: EditorState, api: EditorApi, regionId: number, mode: 'both' | 'translate'): Promise<EditorState> {
  const page = state.page
  if (!page) return state
  try {
    return { page: await api.redoRegion(regionId, page.rev, mode), error: null }
  } catch (e) {
    return hasStatus(e, 409) ? reloaded(api, e, page) : { page, error: e }
  }
}

/**
 * Saves the draft, then redoes the box. Saving first means the engine is sent the corrected original;
 * a failed save stops here so the redo never runs on the old text. English typed in the box is left
 * out of the save: the redo overwrites it, and saving it would file machine-replaced text as a kept
 * fix. Apply stays the only way to make one.
 */
export async function saveThenRedo(
  state: EditorState,
  api: EditorApi,
  regionId: number,
  next: ScanlateRegionFields,
  mode: 'both' | 'translate',
): Promise<EditorState> {
  const { translated_text: _typed, ...withoutEnglish } = next
  const saved = await applyEdit(state, api, regionId, withoutEnglish)
  if (saved.error) return saved
  return redoBox(saved, api, regionId, mode)
}

/** One DELETE for the box, carrying the rev of the last response. */
export async function deleteBox(state: EditorState, api: EditorApi, regionId: number): Promise<EditorState> {
  const page = state.page
  if (!page || !page.regions.some((r) => r.id === regionId)) return state
  try {
    return { page: await api.deleteRegion(regionId, page.rev), error: null }
  } catch (e) {
    return hasStatus(e, 409) ? reloaded(api, e, page) : { page, error: e }
  }
}

/** Remove brush: one POST of the painted strokes; the server paints them out and starts the re-render. */
export async function eraseStrokes(state: EditorState, api: EditorApi, strokes: ScanlateEraseStroke[]): Promise<EditorState> {
  const page = state.page
  if (!page || strokes.length === 0) return state
  try {
    return { page: await api.erase(strokes, page.rev), error: null }
  } catch (e) {
    return hasStatus(e, 409) ? reloaded(api, e, page) : { page, error: e }
  }
}

export async function undoEdit(state: EditorState, api: EditorApi): Promise<EditorState> {
  const page = state.page
  if (!page) return state
  try {
    return { page: await api.undo(page.rev), error: null }
  } catch (e) {
    return hasStatus(e, 409) ? reloaded(api, e, page) : { page, error: e }
  }
}

export interface Draft {
  text: string
  source: string
  fontCategory: string
  kind: string
  size: string
  color: string | null
  locked: boolean
  skip: boolean
  align: string | null
  outline: string | null
  spacing: string
  tilt: string
  shadow: boolean
  gradient: string | null
  stretchX: string
  stretchY: string
}

export function draftOf(r: ScanlateRegion): Draft {
  return { text: r.translated_text, source: r.source_text, fontCategory: r.font_category, kind: r.kind, size: String(r.font_size), color: r.text_color, locked: r.locked, skip: r.skip, align: r.align, outline: r.outline, spacing: r.line_spacing === null ? '' : String(r.line_spacing), tilt: r.tilt === null ? '' : String(r.tilt), shadow: !!r.effects?.shadow, gradient: r.effects?.gradient ?? null, stretchX: r.effects?.stretch_x ? String(r.effects.stretch_x) : '', stretchY: r.effects?.stretch_y ? String(r.effects.stretch_y) : '' }
}

/** The size as a whole number the server accepts, or null. */
export function parseSize(size: string): number | null {
  if (!/^\d+$/.test(size.trim())) return null
  const n = Number(size)
  return n >= MIN_FONT_SIZE && n <= MAX_FONT_SIZE ? n : null
}

/** The line spacing as a multiplier the server accepts, null for the automatic one, undefined if it is not a number in range. */
export function parseSpacing(spacing: string): number | null | undefined {
  if (spacing.trim() === '') return null
  const n = Number(spacing)
  return Number.isFinite(n) && n >= 0.7 && n <= 1.6 ? n : undefined
}

/** The tilt in degrees the server accepts (0 sets the lettering level), null for the automatic one, undefined if it is not a number in range. */
export function parseTilt(tilt: string): number | null | undefined {
  if (tilt.trim() === '') return null
  const n = Number(tilt)
  return Number.isFinite(n) && n >= -45 && n <= 45 ? n : undefined
}

/** A stretch factor the server accepts, null for none (empty or 1), undefined if it is not a number in range. */
export function parseStretch(stretch: string): number | null | undefined {
  if (stretch.trim() === '') return null
  const n = Number(stretch)
  if (!Number.isFinite(n) || n < 0.5 || n > 2.5) return undefined
  return n === 1 ? null : n
}

/** The effects the draft sets, or null when it sets none (which puts plain lettering back). */
export function draftEffects(d: Draft): NonNullable<Effects> | null {
  const stretchX = parseStretch(d.stretchX) ?? null
  const stretchY = parseStretch(d.stretchY) ?? null
  if (!d.shadow && !d.gradient && stretchX === null && stretchY === null) return null
  return { shadow: d.shadow, gradient: d.gradient, stretch_x: stretchX, stretch_y: stretchY }
}

export function draftValid(d: Draft): boolean {
  return d.text.length <= MAX_REGION_TEXT_CHARS && d.source.length <= MAX_REGION_TEXT_CHARS && parseSize(d.size) !== null && parseSpacing(d.spacing) !== undefined && parseTilt(d.tilt) !== undefined
    && parseStretch(d.stretchX) !== undefined && parseStretch(d.stretchY) !== undefined
}

/** Whether the draft holds text or settings Apply has not saved yet. */
export function draftDirty(region: ScanlateRegion, d: Draft): boolean {
  return Object.keys(changedFields(region, draftFields(d))).length > 0
}

/**
 * Starts a render, retrying while another Scanlate job holds the title (409): the render job is
 * exclusive per title, so a render started right after a Save page or a redo would be refused.
 * Any other error is returned at once; so is the last 409 once `tries` are used up.
 */
export async function renderWhenFree(
  render: () => Promise<ScanlateJobStarted>,
  opts: { tries: number; waitMs: number } = { tries: 5, waitMs: 2000 },
): Promise<ScanlateJobStarted | { error: unknown }> {
  let last: unknown
  for (let i = 0; i < opts.tries; i++) {
    try {
      return await render()
    } catch (e) {
      if (!hasStatus(e, 409)) return { error: e }
      last = e
      if (i < opts.tries - 1) await new Promise((r) => setTimeout(r, opts.waitMs))
    }
  }
  return { error: last }
}

export interface BoxDraft {
  id: number
  draft: Draft
}

/** Apply for one box or several, one PATCH each, stopping at the first refusal. `saved`: the boxes the server took. */
export async function applyDrafts(state: EditorState, api: EditorApi, boxes: BoxDraft[]): Promise<EditorState & { saved: BoxDraft[] }> {
  let now: EditorState = { ...state, error: null }
  const saved: BoxDraft[] = []
  for (const box of boxes) {
    now = await applyEdit(now, api, box.id, draftFields(box.draft))
    if (now.error) break
    saved.push(box)
  }
  return { ...now, saved }
}

/** What Apply sends for a valid draft (changedFields drops what did not change). */
export function draftFields(d: Draft): ScanlateRegionFields {
  return { translated_text: d.text, source_text: d.source, font_category: d.fontCategory, kind: d.kind, font_size: parseSize(d.size) ?? undefined, text_color: d.color, locked: d.locked, skip: d.skip, align: d.align, outline: d.outline, line_spacing: parseSpacing(d.spacing) ?? null, tilt: parseTilt(d.tilt) ?? null, effects: draftEffects(d) }
}

export type PictureStatus = { kind: 'current' | 'undrawn' | 'failed' } | { kind: 'drawing'; message: string }

/** What the editor says about the typeset picture: a failure outranks the job still being watched. */
export function pictureStatus(at: { failed: boolean; drawing: boolean; message: string; undrawn: boolean }): PictureStatus {
  if (at.failed) return { kind: 'failed' }
  if (at.drawing) return { kind: 'drawing', message: at.message }
  return { kind: at.undrawn ? 'undrawn' : 'current' }
}
