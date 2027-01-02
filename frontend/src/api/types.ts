// Hand-maintained mirrors of the API contract (api/schemas/).
// Newer shapes are generated into api/generated/schema.d.ts; change both sides together here.

export interface ErrorInfo {
  code:
    | 'validation_error'
    | 'not_found'
    | 'unsupported_operation'
    | 'dependency_unavailable'
    | 'application_error'
    | 'internal_error'
    | string
  message: string
  details?: unknown
}

export interface HealthResponse {
  status: string
}

export interface MetaResponse {
  app: string
  api_version: string
  environment: string
  // True when the viewer is at the PC (PC-only routes would allow the request).
  local?: boolean
  // The PC window's Owner/Guest state; null or missing anywhere else.
  pc_profile?: { pin_set: boolean; guest: boolean } | null
  // False for an area the server has switched off; a missing name means on.
  features?: Record<string, boolean>
}

export interface DramaSummary {
  id: number
  title_zh: string | null
  title_en: string | null
  author: string | null
  studio: string | null
  director: string | null
  voice_actors: string | null
  status: string | null
  source_language: string | null
  media_type: string | null
  content_mode: string | null
  series_id: number | null
  // Stream / release date, YYYY-MM-DD; empty or missing = unknown.
  release_date?: string | null
  translation_engine: string | null
  custom_tags: string[]
  created_at: string | null
  updated_at: string | null
  // Library list only: hidden from the household, and created by the signed-in viewer.
  is_private?: boolean | null
  owned_by_me?: boolean | null
  // Library list only: the signed-in viewer owns it, so they may delete it from any device.
  made_by_me?: boolean | null
  // Library list only: how far the title's lines are.
  line_count?: number
  translated_count?: number
  has_cover_art?: boolean
  // What the title has to play: a video (file or one kept on YouTube) or sound; null for neither.
  original_media?: 'video' | 'audio' | null
  // Library list only: new chapters found by a source check and not yet dismissed.
  new_chapters?: number
  followed?: boolean
  // Library list only: how far the household has read (0 to 100), and a comic's chapters without a read mark.
  read_percent?: number
  unread_chapters?: number
}

export interface DramaDetail extends DramaSummary {
  // Only after a series change: names fixed in the lines to the series' spellings.
  names_fixed?: number
  summary: string | null
  genre: string | null
  publication_status: string | null
  chapter_count: number | null
  source_url?: string | null
  episode_number?: number | null
  episode_summary?: string | null
  episode_brief?: string | null
  narration_language: string | null
  author_romanized: string | null
  studio_romanized: string | null
  director_romanized: string | null
  voice_actors_romanized: string | null
  series_instructions: string | null
  has_audio: boolean
  has_novel_reference: boolean
  has_cover_art: boolean
  keep_original?: boolean
  series_glossary_only?: boolean
  added_via?: string | null
}

export interface DramaListResponse {
  items: DramaSummary[]
  count: number
  // Titles in series hidden from the Library (counted when a `view` was asked for).
  hidden_count?: number
}

export interface DramaFilters {
  search?: string
  studio?: string
  author?: string
  voice_actor?: string
  status?: string
  source_language?: string
  media_type?: string
  quick_filter?: string
  reading_state?: string
  // main: the Library's own list (hidden series left out unless searching); hidden: only those; unset: every title.
  view?: 'main' | 'hidden'
  tag?: string[]
  // 'false' skips the per-title line counts, which scan every line in the library.
  progress?: 'false'
}
