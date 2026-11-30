// Quick read cache card (api/routers/disk_usage_routes.py). Both calls are PC only.
import { getJson, postJson, type Fetch } from './client'
import { pcOnlyFetch } from './pcOnly'

export type QuickReadCacheStats = { bytes: number; pages: number; oldest_days: number }

export const getQuickReadCache = (f?: Fetch) => getJson<QuickReadCacheStats>('/api/data-usage/quick-read-cache', f)

export const clearQuickReadCache = (olderThanDays: number | null, f?: Fetch) =>
  postJson<{ cleared_pages: number }>(
    '/api/data-usage/quick-read-cache/clear', olderThanDays === null ? {} : { older_than_days: olderThanDays }, pcOnlyFetch(f))
