// Sources tools (api/routers/sources_tools_routes.py).
//
//   POST /api/sources/url/preflight        {url}                 -> {job_id: 'sources_url_preflight'}
//   POST /api/sources/url/preview-pasted   {url, html}           -> PastedPreview (parse only)
//   POST /api/sources/url/import-pasted    {url, html, drama_id} -> {job_id: 'sourceimport_<drama>'}
//   POST /api/sources/url/identify-media   {url, html?}          -> {job_id: 'sources_url_identify'}
//   GET  /api/sources/url/identify-media/resource?run_id&index   -> full URL (PC only)
//   GET  /api/sources/url/extractions?limit                      -> SourceExtraction[] (admin)
//   DELETE /api/sources/url/extractions/{id}                     -> 204 (admin; removes the list entry only)
//
// Job results: GET /api/sources/jobs/{id}/result (useSourcesJob). Pasted text is
// sent, parsed on the server and never shown back.
import type { SourcesJobStarted } from '../types/sources'
import type { MediaResourceUrl, PastedPreview, SourceExtraction } from '../types/sourcesTools'
import { deleteJson, getJson, postJson, type Fetch } from './client'
import { pcOnlyFetch } from './pcOnly'

export const PREFLIGHT_JOB_ID = 'sources_url_preflight'
export const IDENTIFY_JOB_ID = 'sources_url_identify'
// The server's cap on pasted page source (bytes of UTF-8).
export const MAX_PASTED_HTML_BYTES = 5_000_000

export const startPreflight = (url: string, f?: Fetch) =>
  postJson<SourcesJobStarted>('/api/sources/url/preflight', { url }, f)

export const previewPasted = (url: string, html: string, f?: Fetch) =>
  postJson<PastedPreview>('/api/sources/url/preview-pasted', { url, html }, f)

export const startPastedImport = (url: string, html: string, drama_id: number, f?: Fetch) =>
  postJson<SourcesJobStarted>('/api/sources/url/import-pasted', { url, html, drama_id }, f)

export const startIdentifyMedia = (url: string, html?: string | null, f?: Fetch) =>
  postJson<SourcesJobStarted>('/api/sources/url/identify-media', html ? { url, html } : { url }, f)

export const getIdentifiedResource = (run_id: string, index: number, f?: Fetch) =>
  getJson<MediaResourceUrl>(
    `/api/sources/url/identify-media/resource?run_id=${encodeURIComponent(run_id)}&index=${index}`,
    pcOnlyFetch(f),
  )

export const listExtractions = (limit = 15, f?: Fetch) =>
  getJson<SourceExtraction[]>(`/api/sources/url/extractions?limit=${limit}`, f)

export const deleteExtraction = (id: number, f?: Fetch) =>
  deleteJson<unknown>(`/api/sources/url/extractions/${id}`, f)

/** UTF-8 size of pasted text, to refuse over-cap pastes before sending. */
export const utf8Bytes = (s: string) => new TextEncoder().encode(s).length
