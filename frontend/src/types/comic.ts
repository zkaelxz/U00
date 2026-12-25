// Comic viewer API shapes (/api/scanlate/dramas/{id}: pages, regions
// and progress). No filenames or paths ever come back from these routes.
import type { components } from '../api/generated/schema'

type Schemas = components['schemas']

export type ComicVariant = 'original' | 'rendered'

export interface ComicPageInfo {
  id: number
  // 1-based page number in the drama (page 1 is ordinal 1).
  ordinal: number
  width: number | null
  height: number | null
  has_rendered: boolean
  has_regions: boolean
  // Text left as drawn (a title, credits, a big sound effect) that a tap can translate. Absent from older servers.
  has_left_text?: boolean
  // Changes when the file is rewritten (e.g. re-typeset); used as a cache-buster.
  image_version: number | string | null
  // The chapter group this page is in ('unknown' for pages with no chapter data).
  // Absent from older servers.
  chapter_id?: string | null
  // 1-based position within the chapter group.
  chapter_page?: number
  // Marked "not part of the story" (credits, promos). Still listed here.
  hidden?: boolean
  // Marked as a cover: shown as drawn, left alone by automatic runs.
  cover?: boolean
  // Looks like a cover or title page (a hint to confirm, nothing is marked by it).
  cover_guess?: boolean
}

export type ComicChapter = Schemas['ComicChapter']
export type ComicChapterMarksRequest = Schemas['ComicChapterMarksRequest']
export type ComicChapterMarks = Schemas['ComicChapterMarks']

// C1: GET /pages
export interface ComicPagesResponse {
  drama_id: number
  media_type: string | null
  // Always sent: 'paged' for manga, 'vertical' for everything else.
  reading_mode_default: 'paged' | 'vertical'
  page_count: number
  pages: ComicPageInfo[]
  hidden_count?: number
  // 'ja', 'zh' or 'ko'; empty from older servers.
  source_language?: string
  // Reading-order chapter groups; empty from older servers.
  chapters: ComicChapter[]
}

export type ComicRegion = Schemas['ComicRegion']

// C3: GET /pages/{page_id}/regions (boxes in original-image pixels)
export interface ComicRegionsResponse {
  page_id: number
  width: number | null
  height: number | null
  regions: ComicRegion[]
  // Absent from older servers.
  left_as_drawn?: ComicRegion[]
}

// GET /pages/{page_id}/panels: fractions of the page, in reading order; empty means show the whole page.
export type ComicPanel = Schemas['ComicPanel']
export type ComicPagePanels = Schemas['ComicPagePanels']

// C4 / C5: GET and POST /progress (last_page is 1-based)
export type ComicProgress = Schemas['ComicProgress']

// GET and POST /view-prefs: how the title was last shown, kept on the server so it follows the reader to another device.
export type ComicViewPrefsView = Schemas['ComicViewPrefsView']
export type ComicViewPrefs = Schemas['ComicViewPrefs']

// POST /pages/visibility: page ids, or the first/last `count` pages of a chapter.
export type ComicVisibilityRequest = Schemas['ComicVisibilityRequest']

export type ComicVisibilityResult = Schemas['ComicVisibilityResult']

export type ComicCoverRequest = Schemas['ComicCoverRequest']

export type ComicCoverResult = Schemas['ComicCoverResult']

export type ComicStartChapterRequest = Schemas['ComicStartChapterRequest']

export type ComicStartChapterResult = Schemas['ComicStartChapterResult']

export type ComicResliceRequest = Schemas['ComicResliceRequest']

export type ComicResliceResult = Schemas['ComicResliceResult']

export type ComicSourceChapter = Schemas['ComicSourceChapter']

export type ComicSourceChapters = Schemas['ComicSourceChapters']
