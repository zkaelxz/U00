// Diagnostics > Loaded now > Models in memory (api/routers/loaded_models_routes.py). The read is
// open to anyone who can read Settings; freeing the app's models is PC only.
import { getJson, postJson, type Fetch } from './client'
import { pcOnlyFetch } from './pcOnly'

type OllamaLoaded = {
  state: 'running' | 'not_running' | 'not_local' | 'unavailable'
  models: { name: string; size_bytes: number; vram_bytes: number; unloads_in_seconds?: number | null }[]
}
type AppLoaded = {
  state: 'ok' | 'unavailable'
  models: {
    name: string; kind: string; device: 'GPU' | 'CPU' | 'Unknown'
    size_bytes?: number | null; loaded_seconds?: number | null; idle_seconds?: number | null
  }[]
}
type GpuMemory = {
  state: 'ok' | 'unknown'
  name?: string | null
  total_bytes?: number | null
  used_bytes?: number | null
  free_bytes?: number | null
}
export type KeepFreeMemory = {
  state: 'ok' | 'unknown'
  total_bytes: number | null
  free_bytes: number | null
  reserved_bytes: number
}
export type LoadedModels = {
  checked_at: string
  ollama: OllamaLoaded
  app: AppLoaded
  gpu: GpuMemory
  memory: { vram: KeepFreeMemory; ram: KeepFreeMemory }
  llama_cpp_running: boolean
  gpu_job_running: boolean
  gpu_job_seconds?: number | null
}

const BASE = '/api/settings/loaded-models'

export const getLoadedModels = (f?: Fetch) => getJson<LoadedModels>(BASE, f)
export const freeAppModels = (f?: Fetch) =>
  postJson<LoadedModels>(`${BASE}/free-app-models`, { confirm: true }, pcOnlyFetch(f))
