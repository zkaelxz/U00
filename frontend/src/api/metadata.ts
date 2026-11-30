import type { DramaDetail } from './types'
import { apiUrl, getJson, postJson, postMultipart, type Fetch } from './client'
import type {
  AutofillRequest, AutofillSuggestion, CoverArtResult, KnownPlatform, MediaAnalysis, RomanizeCreditsResult, SiteCoverResult, SourceProgressResult,
} from '../types/workspace'

const base = (id: number) => `/api/metadata/dramas/${id}`

export const analyzeMedia = (id: number, f: Fetch = fetch) =>
  postJson<MediaAnalysis>(`${base(id)}/analyze-media`, undefined, f)

// Writes nothing: returns suggested values only.
export const suggestMetadata = (id: number, req: AutofillRequest, f: Fetch = fetch) =>
  postJson<AutofillSuggestion>(`${base(id)}/autofill`, req, f)

// `fields` must hold only the values the user accepted.
export const applyMetadata = (id: number, fields: Record<string, string>, f: Fetch = fetch) =>
  postJson<DramaDetail>(`${base(id)}/autofill/apply`, fields, f)

// Writes only the *_romanized credit fields; `engine` defaults to the drama's.
export const romanizeCredits = (id: number, engine?: string, f: Fetch = fetch) =>
  postJson<RomanizeCreditsResult>(`${base(id)}/romanize-credits`, engine ? { engine } : {}, f)

// Known official platforms for the auto-fill box (read-only list).
export const listPlatforms = (f: Fetch = fetch) =>
  getJson<{ platforms: KnownPlatform[] }>('/api/discover/platforms', f).then((r) => r.platforms)

// Cover art: upload is media.upload (checked and re-encoded server side).
export function uploadCover(id: number, file: File, f?: Fetch) {
  const form = new FormData()
  form.append('file', file)
  return postMultipart<CoverArtResult>(`/api/dramas/${id}/cover`, form, f)
}

// One frame of the title's own video becomes the cover (media.upload).
export const makeCoverFromVideo = (id: number, f: Fetch = fetch) =>
  postJson<CoverArtResult>(`/api/dramas/${id}/cover/from-video`, {}, f)

// Asks the title's own site (through its paced client) for the series picture and makes it the cover.
export const refreshCoverFromSite = (id: number, f: Fetch = fetch) =>
  postJson<SiteCoverResult>(`/api/dramas/${id}/cover/from-site`, {}, f)

// Reads the chapter count and publication status the title's own link gives (Manga and novel only).
export const refreshSourceProgress = (id: number, f: Fetch = fetch) =>
  postJson<SourceProgressResult>(`/api/dramas/${id}/source-progress`, {}, f)

// An <img src>; `v` busts the browser cache after a new upload.
export const coverUrl = (id: number, v: number | string = 0) =>
  apiUrl(`/api/dramas/${id}/cover${v ? `?v=${encodeURIComponent(String(v))}` : ''}`)

// The small copy for lists and tiles; the full cover is up to 25 megapixels.
export const coverThumbUrl = (id: number) => apiUrl(`/api/dramas/${id}/cover?size=thumb`)
