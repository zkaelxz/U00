import { browserStorage, readPref } from '../hooks/usePersistedState'
import type { DramaCreateRequest, DramaDeleteResult } from '../types/library'

// Caps mirror api/schemas/library.py DramaCreateRequest.
export const MAX_NAME_LEN = 300
export const MAX_SUMMARY_LEN = 5000
export const MAX_URL_LEN = 2000
export const SOURCE_LANGUAGES = ['zh', 'ja', 'ko', 'id', 'th']
// Comics are read with Chinese, Japanese and Korean OCR only.
export const COMIC_SOURCE_LANGUAGES = ['zh', 'ja', 'ko']
// Choices offered when creating a drama. 'music' and 'other' were dropped from
// the picker (user decision 2026-09-29); the API still accepts them so older
// dramas that use them keep loading and saving.
export const MEDIA_TYPES = [
  'audio_drama', 'video_drama', 'anime', 'novel', 'manhwa', 'manga', 'manhua',
  'asmr', 'streamer_vod',
]

export function validateCreate(form: DramaCreateRequest): string | null {
  if (!SOURCE_LANGUAGES.includes(form.source_language)) return 'Choose a source language.'
  // With a link and no name, the server names the title from the link.
  if (!(form.title_en ?? '').trim() && !(form.title_zh ?? '').trim() && !(form.source_url ?? '').trim()) {
    return 'Enter an English or original title, or a link.'
  }
  const link = (form.source_url ?? '').trim()
  if (link && !/^https?:\/\/\S+$/i.test(link)) return 'The link must start with http:// or https://.'
  if (link.length > MAX_URL_LEN) return `The link is too long (max ${MAX_URL_LEN} characters).`
  const names = [
    ['title_en', 'English title'], ['title_zh', 'Original title'], ['author', 'Author'], ['studio', 'Studio'],
    ['director', 'Director'], ['voice_actors', 'Voice actors'],
  ] as const
  for (const [key, name] of names) {
    if ((form[key] ?? '').length > MAX_NAME_LEN) {
      return `${name} is too long (max ${MAX_NAME_LEN} characters).`
    }
  }
  if ((form.summary ?? '').length > MAX_SUMMARY_LEN) {
    return `Summary is too long (max ${MAX_SUMMARY_LEN} characters).`
  }
  if (form.new_series_name != null) {
    if (!form.new_series_name.trim()) return 'Enter a name for the new series.'
    if (form.new_series_name.length > MAX_NAME_LEN) return `Series name is too long (max ${MAX_NAME_LEN} characters).`
  }
  return null
}

// The control to focus for the first two problems validateCreate reports; the rest have no single field.
export function createProblemField(form: DramaCreateRequest): 'source_language' | 'title_en' | null {
  if (!SOURCE_LANGUAGES.includes(form.source_language)) return 'source_language'
  if (!(form.title_en ?? '').trim() && !(form.title_zh ?? '').trim() && !(form.source_url ?? '').trim()) return 'title_en'
  return null
}

// Series picker value for "create a new series".
export const NEW_SERIES = 'new'

export interface CreateExtras {
  series: string // '' none, NEW_SERIES, or a series id
  newSeriesName: string
  // '' none, a profile id, or DEFAULT_PROFILE while nothing was chosen (the default
  // profile, if one is set, is used).
  preset: string
}

export const DEFAULT_PROFILE = 'default'

// The profile the New title select shows: the user's pick, else the default.
export function chosenProfile(preset: string, items: { id: number; is_default?: boolean }[] | undefined): string {
  if (preset !== DEFAULT_PROFILE) return preset
  const def = items?.find((p) => p.is_default)
  return def ? String(def.id) : ''
}

// The body POST /api/dramas gets: blank optional text is left out, and
// series_id / new_series_name are never both sent.
export function buildCreateRequest(form: DramaCreateRequest, extras: CreateExtras): DramaCreateRequest {
  const out: DramaCreateRequest = { source_language: form.source_language }
  for (const k of ['title_en', 'title_zh', 'author', 'studio', 'director', 'voice_actors', 'summary', 'release_date', 'source_url'] as const) {
    const v = (form[k] ?? '').trim()
    if (v) out[k] = v
  }
  if (form.media_type) out.media_type = form.media_type
  if (extras.series === NEW_SERIES) out.new_series_name = extras.newSeriesName
  else if (extras.series) out.series_id = Number(extras.series)
  if (extras.preset && extras.preset !== DEFAULT_PROFILE) out.preset_id = Number(extras.preset)
  return out
}

export const canConfirmDelete = (typed: string) => typed === 'DELETE'

// Parity L18/L19: the same limit services/library_service._clean_name applies.
export const RENAME_MAX = 100

// null when the name can be sent; unchanged names are not sent at all.
export function validateRename(name: string, current: string): string | null {
  const t = name.trim()
  if (!t) return 'Give it a name.'
  if (t.length > RENAME_MAX) return `A name is at most ${RENAME_MAX} characters.`
  if (t === current) return 'That is already its name.'
  return null
}

// The note to keep on screen after a delete: the server's own plain-English
// warning when the drama is gone but some of its files were left behind.
export const deleteNotice = (r: DramaDeleteResult): string | null => r.warning?.trim() || null

// A Library "More" section with nothing in it renders nothing (react-ui-guidelines rule 8);
// an error keeps it visible so a failed load is not silently hidden.
export const showFold = (count: number | undefined, error: unknown): boolean => !(count === 0 && !error)

interface HistoryGroup<T> {
  entry: T // the most recent row of the run
  count: number
}

// Collapses runs of consecutive rows for the same drama (the list is newest
// first, and the API records one row per progress save) into one row + count.
export function groupHistory<T extends { drama_id: number }>(rows: T[]): HistoryGroup<T>[] {
  const out: HistoryGroup<T>[] = []
  for (const row of rows) {
    const last = out[out.length - 1]
    if (last && last.entry.drama_id === row.drama_id) last.count += 1
    else out.push({ entry: row, count: 1 })
  }
  return out
}

/** A blank New title form with the link filled in and the last language and type chosen, as CreateForm would start it. */
export function formForLink(link: string): DramaCreateRequest {
  const language = readPref(browserStorage(), 'library.newDrama.language', 'zh')
  const type = readPref(browserStorage(), 'library.newDrama.mediaType', 'audio_drama')
  return {
    source_language: SOURCE_LANGUAGES.includes(language) ? language : 'zh',
    media_type: MEDIA_TYPES.includes(type) ? type : 'audio_drama',
    title_en: '', title_zh: '', author: '', studio: '', director: '', voice_actors: '', summary: '',
    source_url: link,
  }
}
