// The Developer Mode and Quick read keep switches (api/routers/developer_mode_routes.py).
// PC only: from another device both routes answer 403. Reads use a plain fetch (the caller
// treats a 403 as "PC only" and hides the feature); writes go through pcOnlyFetch.
import { deleteJson, getJson, postJson, type Fetch } from './client'
import { pcOnlyFetch } from './pcOnly'

export interface DeveloperModeSettings {
  developer_mode: boolean
  quick_read_keep_pages?: boolean
  live_keep_captions?: boolean
}

export interface LiveKeepUsage {
  sessions: number
  bytes: number
}

export type DeveloperModeSettingsPatch = Partial<DeveloperModeSettings>

const URL = '/api/developer-mode'

export const getDeveloperModeSettings = (f?: Fetch) => getJson<DeveloperModeSettings>(URL, f)

export const getLiveKeepUsage = (f?: Fetch) => getJson<LiveKeepUsage>(`${URL}/live-keep`, f)

export const clearLiveKeep = (f?: Fetch) => deleteJson<{ deleted: number }>(`${URL}/live-keep`, pcOnlyFetch(f))

export const saveDeveloperModeSettings = (patch: DeveloperModeSettingsPatch, f?: Fetch) =>
  postJson<DeveloperModeSettings>(URL, patch, pcOnlyFetch(f))
