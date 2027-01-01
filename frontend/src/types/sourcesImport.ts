// Mirrors api/schemas/sources.py and api/schemas/sources_import.py:
// the paste-a-URL preview, the novel-text URL import, the chapter
// import, tracking (existing TrackedSeries shape) and the Workspace
// video-URL download. Server text is scrubbed; URLs are scheme+host+path.
import type { components } from '../api/generated/schema'

export type UrlContentType = 'video' | 'novel' | 'comic' | 'unknown'
type UrlRoute = 'series' | 'chapter' | 'video' | 'page'

// R1 result (GET /api/sources/jobs/sources_url_preview/result, once done).
export interface UrlPreview {
  kind: 'url_preview'
  content_type: UrlContentType | string
  route: UrlRoute | string
  platform: string | null
  title: string | null
  chapter: string | null
  chapter_id: string | null
  language: string | null
  chapter_count: number | null
  // The source (adapter) name that can open the series, when there is one.
  adapter: string | null
  series_id: string | null
  text_length: number | null
  image_count: number | null
  notes: string[]
  display_url: string | null
}

// not_attempted: the run stopped (cancel, browser check) before this chapter.
// needs_ai: the page loaded but the adapter's layout no longer fits; waits for an AI-recovery confirm.
type ChapterOutcome = 'imported' | 'skipped' | 'failed' | 'not_found' | 'not_attempted' | 'needs_ai'

export interface ChapterImportRow {
  chapter_id: string
  title: string
  outcome: ChapterOutcome | string
  pages?: number | null
  // Why images on the chapter page were left out, one plain reason each.
  skipped_pages?: string[]
  chars?: number | null
  error?: string | null
}

// R3 result (job sourceimport_<drama_id>).
export interface ChapterImportResult {
  kind: 'chapter_import'
  chapters: ChapterImportRow[]
  imported_count: number
  skipped_count: number
  failed_count: number
  // Failed + not attempted ids (the retry set) and whether any exist.
  not_attempted_count: number
  retry_chapter_ids: string[]
  partial: boolean
  cancelled: boolean
  handoff: Record<string, unknown> | null
}

// Save as CBZ (job sources_save): chapter ids only, files on the PC, no path returned.
export interface ChapterSaveRequest {
  series_id: string
  chapter_ids: string[]
}

export interface ChapterSaveRow {
  chapter_id: string
  title: string
  outcome: 'saved' | 'skipped' | 'failed' | 'not_attempted' | 'not_found'
  pages?: number
  error?: string
}

export interface ChapterSaveResult {
  kind: 'chapter_save'
  chapters: ChapterSaveRow[]
  saved_count: number
  skipped_count: number
  failed_count: number
  not_attempted_count: number
  not_found_count: number
  partial: boolean
  cancelled: boolean
  handoff: Record<string, unknown> | null
}

// R2 result (job sourceimport_<drama_id>). needs_review: nothing was written.
export interface UrlImportResult {
  kind: 'url_import'
  needs_review: boolean
  char_count: number
  // A Review extraction was opened for the drama (parity SO10).
  review_open?: boolean
  // With follow_pages: how many pages were read, and why following stopped.
  pages_found?: number
  follow_stop?: string
}

export interface ChapterImportRequest {
  series_id: string
  chapter_ids: string[]
  drama_id: number
}

// POST /api/sources/{name}/import/{chapter_id}/ai-recover (engine required, confirm must be true)
export interface AiRecoverRequest {
  series_id: string
  drama_id: number
  engine: string
  confirm: true
}

export interface UrlDownloadRequest {
  url: string
  audio_only: boolean
  confirm_replace_audio: boolean
  // For one video over 6 h (cap 12 h); never remembered.
  allow_long?: boolean
  // "Only this part", h:mm:ss; either end may be left out.
  part_start?: string
  part_end?: string
  exact_cuts?: boolean
  // "Video quality": the tallest picture to keep; left out means the best on offer.
  max_height?: VideoHeight
  // "Download the same video again": replaces only the media, keeps the lines; url may be empty.
  keep_lines?: boolean
  // Make the video site's own captions the lines (the title must have none); they are kept as hints either way.
  use_site_captions?: boolean
  // A YouTube video link: only the sound is downloaded; the Watch page plays the picture from YouTube.
  keep_video_on_site?: boolean
}

export const VIDEO_HEIGHTS = [2160, 1440, 1080, 720, 480, 360] as const
export type VideoHeight = (typeof VIDEO_HEIGHTS)[number]

// GET /api/sources/{name}/import-state?series_id=&drama_id= --
// which chapters of a series are already in a drama, and the ones the last
// imports left failed or not attempted ("Retry failed chapters (N)").
// status partial: interrupted mid-write -- shown, never retried automatically
// status needs_ai: layout changed -- waits for an AI-recovery confirm, never retried automatically
export type ImportRetryRow = components['schemas']['SourcesImportRetryRow']

export interface ImportState {
  source: string
  series_id: string
  drama_id: number
  imported_chapter_ids: string[]
  retry: ImportRetryRow[]
  retry_count: number
}
