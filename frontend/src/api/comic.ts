// Comic viewer API (routes under /api/scanlate/dramas/{id}). The page list
// and progress need library.read, page text lines.read, saving progress
// lines.edit, and the page images and their panels media.stream (so an <img> can fail with 403).

import type {
  ComicChapterMarks,
  ComicChapterMarksRequest,
  ComicPagePanels,
  ComicPagesResponse,
  ComicCoverRequest,
  ComicCoverResult,
  ComicProgress,
  ComicRegionsResponse,
  ComicViewPrefs,
  ComicViewPrefsView,
  ComicSourceChapters,
  ComicResliceRequest,
  ComicResliceResult,
  ComicStartChapterRequest,
  ComicStartChapterResult,
  ComicVisibilityRequest,
  ComicVisibilityResult,
  ComicVariant,
} from '../types/comic'
import { apiUrl, fetchBody, getJson, getStatus, headStatus, postJson, type Fetch } from './client'

const root = (id: number) => `/api/scanlate/dramas/${id}`

// The <img> src for one page. `version` (C1's image_version) busts the cache
// when a typeset page is rewritten in place.
export function comicImageUrl(
  dramaId: number,
  pageId: number,
  variant: ComicVariant = 'original',
  version: number | string | null = null,
  size: 'full' | 'reader' | 'low' = 'full',
): string {
  const q = new URLSearchParams({ variant })
  if (size !== 'full') q.set('size', size)
  if (version !== null && version !== '') q.set('v', String(version))
  return apiUrl(`${root(dramaId)}/pages/${pageId}/image?${q}`)
}

// The picture behind a comicImageUrl() src, for saving or sharing it. The src carries apiUrl's base, which the client adds again.
// The reader's smaller copy is a lossy re-encode, so the stored picture is asked for instead.
export function fetchComicImage(src: string, f?: Fetch) {
  const base = apiUrl('')
  const [path, query = ''] = src.slice(base.length).split('?')
  const q = new URLSearchParams(query)
  q.delete('size')
  return fetchBody(`${path}?${q}`, {}, (r) => r.blob(), f)
}

export type ImageProblem = 'forbidden' | 'missing' | 'failed'

const problemOf = (status: number): ImageProblem =>
  status === 401 || status === 403 ? 'forbidden' : status === 404 ? 'missing' : 'failed'

// After an <img> fails, ask the server why (HEAD, no body), so the viewer can
// say "needs media playback permission" instead of showing a broken image.
export async function probeImage(url: string, fetchImpl: Fetch = fetch): Promise<ImageProblem> {
  try {
    return problemOf(await headStatus(url, fetchImpl))
  } catch {
    return 'failed'
  }
}

/**
 * For a picture the PC fetches when asked: 'busy' when it refused for now (503), 'ready' when it has the picture after all.
 * Asks with GET, because a route with no HEAD answers every HEAD alike.
 */
export async function probeFetchedImage(url: string, fetchImpl: Fetch = fetch): Promise<ImageProblem | 'busy' | 'ready'> {
  try {
    const status = await getStatus(url, fetchImpl)
    if (status === 503) return 'busy'
    return status >= 200 && status < 300 ? 'ready' : problemOf(status)
  } catch {
    return 'failed'
  }
}

export const comicApi = {
  pages: (id: number, f?: Fetch) => getJson<ComicPagesResponse>(`${root(id)}/pages`, f),
  regions: (id: number, pageId: number, f?: Fetch) =>
    getJson<ComicRegionsResponse>(`${root(id)}/pages/${pageId}/regions`, f),
  panels: (id: number, pageId: number, rtl: boolean, f?: Fetch) =>
    getJson<ComicPagePanels>(`${root(id)}/pages/${pageId}/panels?rtl=${rtl}`, f),
  progress: (id: number, f?: Fetch) => getJson<ComicProgress>(`${root(id)}/progress`, f),
  // Only the page is sent; the server works out percent_complete.
  /** `at_ms`: when the reader was on this page; the answer is the stored place, which may be a newer one. */
  saveProgress: (id: number, page: number, at_ms: number, f?: Fetch) =>
    postJson<ComicProgress>(`${root(id)}/progress`, { page, at_ms, sent_at_ms: Date.now() }, f),
  viewPrefs: (id: number, f?: Fetch) => getJson<ComicViewPrefsView>(`${root(id)}/view-prefs`, f),
  saveViewPrefs: (id: number, prefs: ComicViewPrefs, f?: Fetch) =>
    postJson<ComicViewPrefs>(`${root(id)}/view-prefs`, prefs, f),
  sourceChapters: (id: number, f?: Fetch) => getJson<ComicSourceChapters>(`${root(id)}/source-chapters`, f),
  setVisibility: (id: number, body: ComicVisibilityRequest, f?: Fetch) =>
    postJson<ComicVisibilityResult>(`${root(id)}/pages/visibility`, body, f),
  setCovers: (id: number, body: ComicCoverRequest, f?: Fetch) =>
    postJson<ComicCoverResult>(`${root(id)}/pages/covers`, body, f),
  markChapters: (id: number, body: ComicChapterMarksRequest, f?: Fetch) =>
    postJson<ComicChapterMarks>(`${root(id)}/chapters/marks`, body, f),
  startChapter: (id: number, body: ComicStartChapterRequest, f?: Fetch) =>
    postJson<ComicStartChapterResult>(`${root(id)}/pages/start-chapter`, body, f),
  reslice: (id: number, body: ComicResliceRequest, f?: Fetch) =>
    postJson<ComicResliceResult>(`${root(id)}/pages/reslice`, body, f),
}
