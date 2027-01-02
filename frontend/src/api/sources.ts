// Sources page: the registry (api/routers/sources_catalog_routes.py) and the
// paced search/series jobs (api/routers/sources_search_routes.py).
//
// Search, series and job results are `library.read`. Dismiss/untrack are
// `sources.import`. Everything in Source settings (switches, health reset,
// cache, profiles, pacing) is admin/PC-only, so it goes through pcOnlyFetch
// (X-Baihe-Local; a 403 marks the tab remote). Bodies never carry URLs:
// search takes text and source names, series takes an id. The exceptions
// are PC-only: sign-in and "Test now" take a page on the source's own site
// (the server checks it), and the proxy URL, which is never read back.
import type {
  SourceAttempt,
  SourceChapterMatch,
  SourceSigninForgetResult,
  SourceTier,
  SourceCacheStats,
  SourceDetail,
  ExtensionOnlyMark,
  MovingSeries,
  SourceHealth,
  SourceMigration,
  SourceMoveDone,
  SourceMovePreview,
  SourceNotification,
  SourceProfileDomain,
  SourceProfileVersion,
  SourcesJobResult,
  SourcesJobStarted,
  SourcesSettings,
  SourcesSettingsUpdate,
  SourcePace,
  SourceSummary,
  TrackedSeries,
} from '../types/sources'
import { apiUrl, getJson, postJson, type Fetch } from './client'
import { pcOnlyFetch } from './pcOnly'

const BASE = '/api/sources'
const seg = (s: string) => encodeURIComponent(s)

export const SEARCH_JOB_ID = 'sources_search'
export const seriesJobId = (source: string) => `sources_series_${source}`
export const CHECK_JOB_ID = 'sources_chapter_check'
export const signinJobId = (source: string) => `sources_signin_${source}`
export const tierTestJobId = (source: string) => `sources_tiertest_${source}`
export const stageCheckJobId = (source: string) => `sources_stagecheck_${source}`

// Reads
export const listSources = (f?: Fetch) => getJson<SourceSummary[]>(BASE, f)
export const getSource = (name: string, f?: Fetch) => getJson<SourceDetail>(`${BASE}/${seg(name)}`, f)
export const listTracked = (f?: Fetch) => getJson<TrackedSeries[]>(`${BASE}/tracked`, f)
export const listNotifications = (f?: Fetch) => getJson<SourceNotification[]>(`${BASE}/notifications`, f)
export const getSourcesSettings = (f?: Fetch) => getJson<SourcesSettings>(`${BASE}/settings`, f)
export const listProfiles = (f?: Fetch) => getJson<SourceProfileDomain[]>(`${BASE}/profiles`, f)
export const listAttempts = (name: string, limit = 20, f?: Fetch) =>
  getJson<SourceAttempt[]>(`${BASE}/${seg(name)}/attempts?limit=${limit}`, f)

// Jobs. `sources` is left out unless the search is limited to some sources.
export function startSearch(query: string, sources?: string[], f?: Fetch) {
  return postJson<SourcesJobStarted>(`${BASE}/search`, sources ? { query, sources } : { query }, f)
}
export const BROWSE_JOB_ID = 'sources_browse'
export const startBrowse = (name: string, kind: 'popular' | 'latest', page: number, filters?: Record<string, string>, f?: Fetch) =>
  postJson<SourcesJobStarted>(`${BASE}/${seg(name)}/browse`, filters && Object.keys(filters).length ? { kind, page, filters } : { kind, page }, f)
export const startSeries = (name: string, series_id: string, f?: Fetch) =>
  postJson<SourcesJobStarted>(`${BASE}/${seg(name)}/series`, { series_id }, f)
export const getSourcesJobResult = <R>(jobId: string, f?: Fetch) =>
  getJson<SourcesJobResult<R>>(`${BASE}/jobs/${seg(jobId)}/result`, f)

// New chapters (permission-gated; a 403 shows a banner)
export const dismissNotification = (id: number, f?: Fetch) =>
  postJson<SourceNotification>(`${BASE}/notifications/${id}/dismiss`, undefined, f)
export const restoreNotification = (id: number, f?: Fetch) =>
  postJson<SourceNotification>(`${BASE}/notifications/${id}/restore`, undefined, f)
export const untrackSeries = (source: string, series_id: string, f?: Fetch) =>
  postJson<TrackedSeries[]>(`${BASE}/tracked`, { source, series_id, tracked: false }, f)
// Comic sources only: the chapter check saves the series' new chapters as CBZ files.
export const setTrackedSave = (source: string, series_id: string, save_cbz: boolean, f?: Fetch) =>
  postJson<TrackedSeries[]>(`${BASE}/tracked/save-cbz`, { source, series_id, save_cbz }, f)
// null follows the global Auto-import switch.
export const setTrackedAutoImport = (source: string, series_id: string, auto_import: boolean | null, f?: Fetch) =>
  postJson<TrackedSeries[]>(`${BASE}/tracked/auto-import`, { source, series_id, auto_import }, f)
export const setTrackedDrama = (source: string, series_id: string, drama_id: number | null, f?: Fetch) =>
  postJson<TrackedSeries[]>(`${BASE}/tracked/drama`, { source, series_id, drama_id }, f)

// Moving a series to another source. A left-out query searches for the names stored here.
export const MIGRATE_JOB_ID = 'sources_migrate_search'
export const startMigrateSearch = ({ kind, source, series_id }: MovingSeries, query?: string, f?: Fetch) =>
  postJson<SourcesJobStarted>(`${BASE}/tracked/migrate/search`, { kind, source, series_id, ...(query ? { query } : {}) }, f)
const moveBody = (from: MovingSeries, new_source: string, new_series_id: string) =>
  from.kind === 'saved'
    ? { source_dir: from.source, series_dir: from.series_id, new_source, new_series_id }
    : { source: from.source, series_id: from.series_id, new_source, new_series_id }
export const previewMove = (from: MovingSeries, source: string, series_id: string, f?: Fetch) =>
  postJson<SourceMovePreview>(`${BASE}/${from.kind}/move/preview`, moveBody(from, source, series_id), f)
// Keeps the title, its saved chapters and translated pages; only the link to the site changes.
// markNewSeen: chapters only the new source lists are not announced (a saved folder announces nothing).
export const moveSeries = (from: MovingSeries, source: string, series_id: string, markNewSeen: boolean, f?: Fetch) =>
  postJson<SourceMoveDone>(
    `${BASE}/${from.kind}/move`,
    { ...moveBody(from, source, series_id), ...(from.kind === 'tracked' ? { mark_new_seen: markNewSeen } : {}) }, f,
  )
// Pairs two lists of chapter titles only this device has; answers positions in them.
export const matchChapters = (old: string[], fresh: string[], f?: Fetch) =>
  postJson<SourceChapterMatch>(`${BASE}/chapters/match`, { old, new: fresh }, f)
export const listMigrations = (f?: Fetch) => getJson<SourceMigration[]>(`${BASE}/tracked/migrations`, f)
export const undoMigration = (id: number, f?: Fetch) =>
  postJson<TrackedSeries[]>(`${BASE}/tracked/migrations/${id}/undo`, undefined, f)

export const startCheckNow = (f?: Fetch) => postJson<SourcesJobStarted>(`${BASE}/check-now`, undefined, f)

// Source settings (PC-only)
export const setSourceEnabled = (name: string, enabled: boolean, f?: Fetch) =>
  postJson<SourceSummary>(`${BASE}/${seg(name)}/enabled`, { enabled }, pcOnlyFetch(f))
export const setAdultEnabled = (name: string, enabled: boolean, f?: Fetch) =>
  postJson<SourceSummary>(`${BASE}/${seg(name)}/adult`, { enabled }, pcOnlyFetch(f))
export const setWatermarkAuto = (name: string, enabled: boolean, f?: Fetch) =>
  postJson<SourceSummary>(`${BASE}/${seg(name)}/watermark`, { enabled }, pcOnlyFetch(f))
export const setSourcePace = (name: string, pace: SourcePace, f?: Fetch) =>
  postJson<SourceSummary>(`${BASE}/${seg(name)}/pace`, { pace }, pcOnlyFetch(f))
export const setExtensionOnly = (name: string, extension_only: boolean, note?: string, f?: Fetch) =>
  postJson<ExtensionOnlyMark>(`${BASE}/${seg(name)}/extension-only`, { extension_only, note }, pcOnlyFetch(f))
export const resetSourceHealth = (name: string, f?: Fetch) =>
  postJson<SourceHealth>(`${BASE}/${seg(name)}/health/reset`, undefined, pcOnlyFetch(f))
export const checkSourceStages = (name: string, f?: Fetch) =>
  postJson<SourcesJobStarted>(`${BASE}/${seg(name)}/health/check`, undefined, pcOnlyFetch(f))
export const updateSourcesSettings = (changes: SourcesSettingsUpdate, f?: Fetch) =>
  postJson<SourcesSettings>(`${BASE}/settings`, changes, pcOnlyFetch(f))
export const followRotatingSite = (f?: Fetch) =>
  postJson<SourcesSettings>(`${BASE}/settings/rotating-site-follow`, {}, pcOnlyFetch(f))
export const clearSourcesCache = (f?: Fetch) =>
  postJson<SourceCacheStats>(`${BASE}/cache/clear`, { confirm: true }, pcOnlyFetch(f))
export const rollbackProfile = (domain: string, kind: string, version: number, f?: Fetch) =>
  postJson<SourceProfileVersion[]>(
    `${BASE}/profiles/${seg(domain)}/${seg(kind)}/rollback`, { version }, pcOnlyFetch(f),
  )

// Sign-in, per-tier tests and the proxy (local_only: PC only)
export const openSignin = (name: string, url: string, f?: Fetch) =>
  postJson<SourcesJobStarted>(`${BASE}/${seg(name)}/signin/open`, { url }, pcOnlyFetch(f))
export const forgetSignin = (name: string, f?: Fetch) =>
  postJson<SourceSigninForgetResult>(`${BASE}/${seg(name)}/signin/forget`, { confirm: true }, pcOnlyFetch(f))
export const startTierTest = (name: string, tier: SourceTier, url: string, f?: Fetch) =>
  postJson<SourcesJobStarted>(`${BASE}/${seg(name)}/tier-test`, { tier, url }, pcOnlyFetch(f))
export const setSourcesProxy = (url: string, f?: Fetch) =>
  postJson<SourcesSettings>(`${BASE}/settings/proxy`, { url }, pcOnlyFetch(f))

// An <img src>: the PC fetches the picture on first use at the site's pace and keeps it, so a page never loads a site's own address.
export const searchCoverUrl = (source: string, seriesId: string) =>
  apiUrl(`/api/sources/${encodeURIComponent(source)}/cover?series_id=${encodeURIComponent(seriesId)}`)

// Reading a chapter in the app without importing it (library.read): the page count, then each picture by index.
export const getChapterPages = (source: string, series_id: string, chapter_id: string, f?: Fetch) =>
  getJson<{ page_count: number }>(`${BASE}/${seg(source)}/chapter-pages?${new URLSearchParams({ series_id, chapter_id })}`, f)
export const sourcePageUrl = (source: string, series_id: string, chapter_id: string, index: number) =>
  apiUrl(`${BASE}/${seg(source)}/page-image?${new URLSearchParams({ series_id, chapter_id, index: String(index) })}`)
