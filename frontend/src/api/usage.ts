// The private feature-use counter (api/routers/usage_routes.py): a page open goes out quietly, and the
// Feature use pane in Diagnostics reads the totals back (this PC only).
import type { UsageOverview } from '../types/diagnostics'
import { getJson, postQuiet, type Fetch } from './client'
import { pcOnlyFetch } from './pcOnly'

export const recordPageOpen = (page: string) => postQuiet('/api/usage/page', { page })

export const getUsage = (f?: Fetch) => getJson<UsageOverview>('/api/diagnostics/usage', pcOnlyFetch(f))
