// Automatic Scanlate routes (api/routers/scanlate_routes.py). Config and run
// notes need library.read; the run, render and export jobs need jobs.start
// (a paid engine also needs engines.paid); page upload is media.upload (an
// admin; from away only while the PC's remote-uploads switch is on).
// Jobs are polled and cancelled through /api/jobs.

import type {
  ScanlateConfig,
  ScanlateLayoutPreview,
  ScanlatePageDetail,
  ScanlateRegionCreate,
  ScanlateRegionEdit,
  ScanlateExportFormat,
  ScanlateEraseStroke,
  ScanlateReplaceApplied,
  ScanlateReplaceChange,
  ScanlateReplacePreview,
  ScanlateReplaceUndone,
  ScanlateJobStarted,
  ScanlateRunNotes,
  ScanlateRunRequest,
  ScanlateUploadResult,
} from '../types/scanlate'
import { artifactUrl, deleteJson, getJson, patchJson, postJson, postMultipart, type Fetch } from './client'

const root = (id: number) => `/api/scanlate/dramas/${id}`

export type ScanlateReplaceRequest = { find: string; replace: string; case_sensitive: boolean; whole_word: boolean }

export const scanlateApi = {
  config: (id: number, f?: Fetch) => getJson<ScanlateConfig>(`${root(id)}/config`, f),
  runNotes: (id: number, f?: Fetch) => getJson<ScanlateRunNotes>(`${root(id)}/run-notes`, f),
  upload: (id: number, files: File[], sliceStrips: boolean, f?: Fetch) => {
    const form = new FormData()
    for (const file of files) form.append('files', file)
    form.append('slice_strips', sliceStrips ? 'true' : 'false')
    return postMultipart<ScanlateUploadResult>(`${root(id)}/pages`, form, f)
  },
  // The page's text boxes with its edit revision (lines.read); the editor sends this rev back with every write.
  page: (id: number, pageId: number, f?: Fetch) => getJson<ScanlatePageDetail>(`${root(id)}/pages/${pageId}`, f),
  // Where typesetting would set each box's lines, worked out from the saved boxes (lines.read); nothing is drawn.
  layoutPreview: (id: number, pageId: number, f?: Fetch) =>
    getJson<ScanlateLayoutPreview>(`${root(id)}/pages/${pageId}/layout-preview`, f),
  // One text box, compare-and-set on expectedRev (lines.edit). `expected` checks the box's own values too.
  editRegion: (id: number, pageId: number, regionId: number, edit: ScanlateRegionEdit, f?: Fetch) =>
    patchJson<ScanlatePageDetail>(`${root(id)}/pages/${pageId}/regions/${regionId}`, edit, f),
  createRegion: (id: number, pageId: number, body: ScanlateRegionCreate, f?: Fetch) =>
    postJson<ScanlatePageDetail>(`${root(id)}/pages/${pageId}/regions`, body, f),
  // The rev is a query parameter because some proxies drop a DELETE body.
  deleteRegion: (id: number, pageId: number, regionId: number, expectedRev: number, f?: Fetch) =>
    deleteJson<ScanlatePageDetail>(`${root(id)}/pages/${pageId}/regions/${regionId}?expected_rev=${expectedRev}`, f),
  // Paints out the brushed strokes and re-renders the page (lines.edit), compare-and-set on expectedRev.
  erase: (id: number, pageId: number, expectedRev: number, strokes: ScanlateEraseStroke[], f?: Fetch) =>
    postJson<ScanlatePageDetail>(`${root(id)}/pages/${pageId}/erase`, { expected_rev: expectedRev, strokes }, f),
  // Chapter-wide find and replace of the English: preview writes nothing; apply needs the previewed count; undo takes back what apply changed.
  replacePreview: (id: number, body: ScanlateReplaceRequest, f?: Fetch) =>
    postJson<ScanlateReplacePreview>(`${root(id)}/replace-text/preview`, body, f),
  replaceApply: (id: number, body: ScanlateReplaceRequest & { expected_matches: number }, f?: Fetch) =>
    postJson<ScanlateReplaceApplied>(`${root(id)}/replace-text`, body, f),
  replaceUndo: (id: number, changes: ScanlateReplaceChange[], f?: Fetch) =>
    postJson<ScanlateReplaceUndone>(`${root(id)}/replace-text/undo`, { changes }, f),
  // The proofreader's "page checked" mark (lines.edit); not an edit, so no rev.
  setChecked: (id: number, pageId: number, checked: boolean, f?: Fetch) =>
    postJson<{ page_id: number; checked: boolean }>(`${root(id)}/pages/${pageId}/checked`, { checked }, f),
  undo: (id: number, pageId: number, expectedRev: number, f?: Fetch) =>
    postJson<ScanlatePageDetail>(`${root(id)}/pages/${pageId}/undo`, { expected_rev: expectedRev }, f),
  // Reads the box's pixels again and translates the result ('both'), or translates its stored original
  // without reading ('translate') (jobs.start plus lines.read), compare-and-set on expectedRev.
  redoRegion: (id: number, pageId: number, regionId: number, expectedRev: number, mode: 'both' | 'translate' = 'both', f?: Fetch) =>
    postJson<ScanlatePageDetail>(`${root(id)}/pages/${pageId}/regions/${regionId}/redo`, { expected_rev: expectedRev, mode }, f),
  run: (id: number, body: ScanlateRunRequest, f?: Fetch) =>
    postJson<ScanlateJobStarted>(`${root(id)}/run`, body, f),
  // pageIds: only those pages (the ones with text boxes); without it, pageId's page or every page.
  render: (id: number, pageId: number | null, f?: Fetch, pageIds?: number[]) =>
    postJson<ScanlateJobStarted>(`${root(id)}/render`, pageIds ? { page_ids: pageIds } : pageId ? { page_id: pageId } : {}, f),
  // typeset=false exports the original pages; the server's default is the typeset ones.
  export: (id: number, formats: ScanlateExportFormat[], f?: Fetch, typeset = true) =>
    postJson<ScanlateJobStarted>(`${root(id)}/export`, typeset ? { formats } : { formats, typeset }, f),
}

// Mirrors services/scanlate_pages_service.job_id: the redo route re-renders under this id and does not return it.
export const scanlateJobId = (id: number) => `scanlate_${id}`

// Download links for the export job's files (media.stream).
export const scanlateExportUrl = (id: number, format: ScanlateExportFormat) =>
  artifactUrl(id, `scanlate_${format}`)
