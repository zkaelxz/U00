// Library admin (route batch 2A, /api/library/admin) and the Library's
// PC-only deletes (presets, voice bank). PC-only calls go through
// pcOnlyFetch (X-Baihe-Local header; a 403 marks the tab remote).
import type {
  ArtifactKind,
  LibraryArtifactInfo,
  LibraryBulkDeleteResult,
  LibraryBulkResult,
  LibraryBulkTranslateStarted,
  LibraryExportStarted,
  LibraryJobStarted,
  LibraryListTag,
  LibraryRestoreCheck,
  LibraryRestoreDone,
  LibraryStatus,
  LibraryStorageCleanResult,
  LibraryStorageScan,
  PresetDeleteResult,
  StoragePreset,
  VoiceBankDeleteResult,
} from '../types/libraryAdmin'
import { apiUrl, getJson, postJson, postMultipart, type Fetch } from './client'
import { pcOnlyFetch } from './pcOnly'

const BASE = '/api/library/admin'

// Confirm words the server checks (library_admin_service *_CONFIRM_TEXT).
const DELETE_WORD = 'DELETE'
const RESTORE_WORD = 'RESTORE'
const CLEAN_WORD = 'CLEAN'

export const bulkSetStatus = (drama_ids: number[], status: LibraryStatus, f?: Fetch) =>
  postJson<LibraryBulkResult>(`${BASE}/bulk/status`, { drama_ids, status }, f)

export const bulkSetTag = (drama_ids: number[], tag: LibraryListTag, present: boolean, f?: Fetch) =>
  postJson<LibraryBulkResult>(`${BASE}/bulk/tags`, { drama_ids, tag, present }, f)

// confirm_share: put private titles in a series everyone sees; without it each such title comes back as "confirm_share".
export type BulkSeries = ({ series_id: number } | { new_series_name: string }) & { confirm_share?: boolean }
export const bulkSetSeries = (drama_ids: number[], series: BulkSeries, f?: Fetch) =>
  postJson<LibraryBulkResult>(`${BASE}/bulk/series`, { drama_ids, ...series }, f)

export const bulkTranslate = (drama_ids: number[], f?: Fetch) =>
  postJson<LibraryBulkTranslateStarted>(`${BASE}/bulk/translate`, { drama_ids }, f)

export const bulkDelete = (drama_ids: number[], f?: Fetch) =>
  postJson<LibraryBulkDeleteResult>(
    `${BASE}/bulk/delete`, { drama_ids, confirm: true, confirm_text: DELETE_WORD }, pcOnlyFetch(f),
  )

// No ids: every translated/dubbed/exported drama.
export const startExport = (drama_ids?: number[], f?: Fetch, include_originals = false) =>
  postJson<LibraryExportStarted>(
    `${BASE}/export`, { ...(drama_ids ? { drama_ids } : {}), ...(include_originals ? { include_originals } : {}) },
    pcOnlyFetch(f),
  )

// Free: redraws comic pages from their saved translations; reads and translates nothing.
export const startTypesetComics = (f?: Fetch) =>
  postJson<LibraryJobStarted>(`${BASE}/typeset-comics`, {}, pcOnlyFetch(f))

export const startBackup = (database_only: boolean, f?: Fetch) =>
  postJson<LibraryJobStarted>(`${BASE}/backup`, { database_only }, pcOnlyFetch(f))

// One person's dramas and series; null: the items owned at the PC.
export const startUserBackup = (user_id: number | null, f?: Fetch) =>
  postJson<LibraryJobStarted>(`${BASE}/backup/user`, user_id === null ? {} : { user_id }, pcOnlyFetch(f))

export const getArtifactInfo = (kind: ArtifactKind, f?: Fetch) =>
  getJson<LibraryArtifactInfo | null>(`${BASE}/artifacts/${kind}/info`, f)

// A plain download link (PC-only GET; the browser streams it).
export const artifactDownloadUrl = (kind: ArtifactKind) => apiUrl(`${BASE}/artifacts/${kind}`)

// What the file holds, beside this library. Changes nothing.
export function checkBackup(file: File | Blob, f?: Fetch) {
  const form = new FormData()
  form.append('file', file)
  return postMultipart<LibraryRestoreCheck>(`${BASE}/restore/check`, form, pcOnlyFetch(f))
}

export function restoreBackup(file: File | Blob, f?: Fetch) {
  const form = new FormData()
  form.append('file', file)
  form.append('confirm', 'true')
  form.append('confirm_text', RESTORE_WORD)
  return postMultipart<LibraryRestoreDone>(`${BASE}/restore`, form, pcOnlyFetch(f))
}

export const scanStorage = (preset: StoragePreset, f?: Fetch) =>
  getJson<LibraryStorageScan>(`${BASE}/storage?preset=${encodeURIComponent(preset)}`, f)

export const cleanStorage = (preset: StoragePreset, f?: Fetch) =>
  postJson<LibraryStorageCleanResult>(
    `${BASE}/storage/clean`, { preset, confirm: true, confirm_text: CLEAN_WORD }, pcOnlyFetch(f),
  )

export const deletePreset = (id: number, f?: Fetch) =>
  postJson<PresetDeleteResult>(`/api/library/presets/${id}/delete`, { confirm: true }, pcOnlyFetch(f))

export const deleteVoiceBankEntry = (id: number, f?: Fetch) =>
  postJson<VoiceBankDeleteResult>(`/api/library/voice-bank/${id}/delete`, { confirm: true }, pcOnlyFetch(f))
