import { fetchBody, getJson, postJson, type Fetch } from './client'
import type { components } from './generated/schema'
import { pcOnlyFetch } from './pcOnly'

// The Series page (api/routers/series_routes.py): list, page, rename,
// delete (PC only) and copy glossary terms in from another series.
export interface SeriesListItem {
  id: number
  name: string
  is_private: boolean
  owned_by_me: boolean
  title_count: number
  glossary_term_count: number
  // The streamer the Library files it under; null: none.
  streamer?: string | null
  hidden_from_library?: boolean
  // A visible title with cover art: /api/dramas/{id}/cover is the folder picture.
  cover_title_id?: number | null
}

interface SeriesTitle {
  id: number
  title_en: string | null
  title_zh: string | null
  media_type: string | null
  status: string | null
  episode_number: number | null
  release_date: string | null
  line_count: number
  translated_count: number
}

export type SpeakerMode = 'auto' | 'solo'

export interface SeriesPageData {
  id: number
  name: string
  is_private: boolean
  owned_by_me: boolean
  can_edit: boolean
  has_instructions: boolean
  glossary_term_count: number
  character_count: number
  speaker_mode: SpeakerMode
  streamer?: string | null
  hidden_from_library?: boolean
  titles: SeriesTitle[]
}

export interface SeriesDeletePreview {
  series_id: number
  name: string
  title_count: number
  glossary_term_count: number
  character_count: number
  translation_memory_count: number
  dismissal_count: number
  word_replacement_count: number
  style_profile_count: number
  has_instructions: boolean
  needs_typed_confirm: boolean
  job_running: boolean
}

interface SeriesDeleteResult {
  deleted: boolean
  series_id: number
  titles_kept: number
  glossary_terms_deleted: number
  characters_deleted: number
}

export interface SeriesCopyTermsPreview {
  series_id: number
  source_series_id: number
  new_count: number
  skipped_count: number
  replacements_new: number
  new_terms: string[]
  skipped_terms: string[]
}

interface SeriesCopyTermsResult {
  series_id: number
  source_series_id: number
  added: number
  skipped: number
  replacements_added: number
}

export interface SeriesTidyItem {
  series_id: number
  name: string
  title_id: number
  title: string
  media_type: string | null
  outcome: 'remove' | 'keep'
  glossary_terms: number
  characters: number
  pre_ticked: boolean
}

export interface SeriesTidyPreview {
  items: SeriesTidyItem[]
  left_out: { reason: string; count: number }[]
}

export interface SeriesTidyResult {
  saved_copy: string | null
  removed: { series_id: number; name: string; title: string }[]
  kept_with_title: { series_id: number; name: string; title: string }[]
  skipped: number[]
}

// One-title series named after their title that could be tidied (PC only; the server saves a library copy first).
export const getSeriesTidy = (f?: Fetch) => getJson<SeriesTidyPreview>('/api/series/tidy', f)

export const tidySeries = (seriesIds: number[], f?: Fetch) =>
  postJson<SeriesTidyResult>('/api/series/tidy', { series_ids: seriesIds }, pcOnlyFetch(f))

export const listAllSeries = (f?: Fetch) => getJson<{ items: SeriesListItem[] }>('/api/series', f)

export const getSeriesPage = (id: number, f?: Fetch) => getJson<SeriesPageData>(`/api/series/${id}`, f)

export const renameSeries = (id: number, name: string, f?: Fetch) =>
  postJson<{ id: number; name: string }>(`/api/series/${id}/rename`, { name }, f)

export const setSeriesSpeakerMode = (id: number, mode: SpeakerMode, f?: Fetch) =>
  postJson<{ series_id: number; speaker_mode: SpeakerMode }>(`/api/series/${id}/speaker-mode`, { mode }, f)

// An empty name clears it; a name matching one already in use (ignoring case) comes back in that spelling.
export const setSeriesStreamer = (id: number, streamer: string, f?: Fetch) =>
  postJson<{ series_id: number; streamer: string | null }>(`/api/series/${id}/streamer`, { streamer }, f)

// A display filter only: who may see or change the titles stays as it was.
export const setSeriesHidden = (id: number, hidden: boolean, f?: Fetch) =>
  postJson<{ series_id: number; hidden: boolean }>(`/api/series/${id}/hidden`, { hidden }, f)

export const getSeriesDeletePreview = (id: number, f?: Fetch) =>
  getJson<SeriesDeletePreview>(`/api/series/${id}/delete-preview`, f)

// The API refuses a series that holds anything unless confirm_text is DELETE;
// the typed word in the UI is the same gate on this side.
export const deleteSeries = (id: number, typed: boolean, f?: Fetch) =>
  postJson<SeriesDeleteResult>(
    `/api/series/${id}/delete`,
    typed ? { confirm: true, confirm_text: 'DELETE' } : { confirm: true },
    pcOnlyFetch(f),
  )

export const getCopyTermsPreview = (id: number, sourceId: number, f?: Fetch) =>
  getJson<SeriesCopyTermsPreview>(`/api/series/${id}/copy-terms-preview?source_series_id=${sourceId}`, f)

export const copyTerms = (id: number, sourceId: number, f?: Fetch) =>
  postJson<SeriesCopyTermsResult>(`/api/series/${id}/copy-terms`, { source_series_id: sourceId }, f)

/** The series' translation memory as TMX text. */
export const exportTmx = (id: number, f?: Fetch) =>
  fetchBody(`/api/series/${id}/translation-memory.tmx`, { method: 'GET' }, (r) => r.text(), f)

export interface SeriesTmxImportResult {
  series_id: number
  added: number
  skipped: number
}

export const importTmx = (id: number, tmx: string, f?: Fetch) =>
  postJson<SeriesTmxImportResult>(`/api/series/${id}/translation-memory/import`, { tmx }, f)

// Series default title settings (api/routers/series_routes.py, series_defaults_service).
export type SettingValue = boolean | number | string

export interface SeriesDefaultsField {
  key: string
  label: string
  group: 'translate' | 'transcribe' | string
  type: 'bool' | 'int' | 'number' | 'choice' | string
  choices?: string[] | null
  min?: number | null
  max?: number | null
}

export interface SeriesDefaults {
  series_id: number
  settings: Record<string, SettingValue>
  fields: SeriesDefaultsField[]
}

export type ApplyMode = 'fill' | 'overwrite'

export interface SeriesDefaultsPreview {
  series_id: number
  mode: ApplyMode
  title_count: number
  changed_titles: number
  fields_changed: number
  job_running: boolean
  titles: {
    id: number
    title_en: string | null
    title_zh: string | null
    changes: Record<string, { from: SettingValue | null; to: SettingValue }>
    unsuited: string[]
  }[]
}

interface SeriesDefaultsApplyResult {
  series_id: number
  mode: ApplyMode
  title_count: number
  titles_changed: number
  fields_changed: number
}

export const getSeriesDefaults = (id: number, f?: Fetch) => getJson<SeriesDefaults>(`/api/series/${id}/defaults`, f)

export const saveSeriesDefaults = (id: number, settings: Record<string, SettingValue>, f?: Fetch) =>
  postJson<SeriesDefaults>(`/api/series/${id}/defaults`, { settings }, f)

export const getDefaultsPreview = (id: number, mode: ApplyMode, f?: Fetch) =>
  getJson<SeriesDefaultsPreview>(`/api/series/${id}/defaults/apply-preview?mode=${mode}`, f)

export const applySeriesDefaults = (id: number, mode: ApplyMode, f?: Fetch) =>
  postJson<SeriesDefaultsApplyResult>(`/api/series/${id}/defaults/apply`, { mode }, f)

// Where a title's settings get their value (api/routers/drama_routes.py, series_defaults_service.title_sources).
export type TitleSettingSources = components['schemas']['TitleSettingSources']

export const getTitleSettingSources = (dramaId: number, f?: Fetch) =>
  getJson<TitleSettingSources>(`/api/dramas/${dramaId}/settings-sources`, f)

// Cross-episode consistency report (series_consistency_service): read-only; a flagged rendering's line ids feed the glossary-flagged redo.
export interface ConsistencyRendering {
  text: string
  kind: 'glossary' | 'other' | 'unnamed'
  count: number
  flagged: boolean
  titles: { drama_id: number; line_count: number; line_ids: number[] }[]
  examples: { drama_id: number; line_id: number; idx: number; en: string }[]
}

export interface ConsistencyTerm {
  term_id: number
  term_original: string
  term_translation: string
  renderings: ConsistencyRendering[]
  flagged_lines: number
}

export interface SeriesConsistencyReport {
  series_id: number
  truncated: boolean
  summary: {
    titles_scanned: number
    lines_scanned: number
    terms_checked: number
    terms_found: number
    names_with_several_renderings: number
    flagged_lines: number
    glossary_missing_lines: number
  }
  terms: ConsistencyTerm[]
}

export const getConsistencyReport = (id: number, f?: Fetch) =>
  getJson<SeriesConsistencyReport>(`/api/series/${id}/consistency-report`, f)

export type SeriesAutoRun = components['schemas']['SeriesAutoRunState']

export const getSeriesAutoRun = (id: number, f?: Fetch) => getJson<SeriesAutoRun>(`/api/series/${id}/auto-run`, f)
export const turnOnSeriesAutoRun = (id: number, ceilingUsd: number, f?: Fetch) =>
  postJson<SeriesAutoRun>(`/api/series/${id}/auto-run/on`, { ceiling_usd: ceilingUsd }, f)
export const turnOffSeriesAutoRun = (id: number, f?: Fetch) =>
  postJson<SeriesAutoRun>(`/api/series/${id}/auto-run/off`, undefined, f)
export const setSeriesAutoRunCeiling = (id: number, ceilingUsd: number, f?: Fetch) =>
  postJson<SeriesAutoRun>(`/api/series/${id}/auto-run/ceiling`, { ceiling_usd: ceilingUsd }, f)
export const continueSeriesAutoRun = (id: number, f?: Fetch) =>
  postJson<SeriesAutoRun>(`/api/series/${id}/auto-run/continue`, undefined, f)
