// Pure helpers for the "Models in memory" card (LoadedModelsCard.tsx).
import type { LoadedModels } from '../../api/loadedModels'
import { activityDuration } from '../jobs/activityFormat'
import { formatDecimalBytes } from '../libraryAdmin/libraryAdmin'

type LoadedRow = { key: string; name: string; where: string; size: string; loaded: string; state: string }

export const OLLAMA_EMPTY: Record<LoadedModels['ollama']['state'], string> = {
  running: 'Nothing loaded in Ollama.',
  not_running: "Ollama isn't running.",
  not_local: 'Ollama is set to another machine, so it is not checked from here.',
  unavailable: 'Ollama is unavailable.',
}

// Where Ollama runs a model, from how much of it sits in video memory.
export function ollamaWhere(size: number, vram: number): string {
  if (!(size > 0) || !(vram > 0)) return 'Ollama · CPU'
  if (vram >= size) return 'Ollama · GPU'
  return `Ollama · ${Math.round((vram / size) * 100)}% GPU / ${Math.round(100 - (vram / size) * 100)}% CPU`
}

export function loadedRows(d: LoadedModels): LoadedRow[] {
  const ollama = d.ollama.models.map((m) => ({
    key: `ollama:${m.name}`,
    name: m.name,
    where: ollamaWhere(m.size_bytes, m.vram_bytes),
    size: formatDecimalBytes(m.size_bytes),
    // Ollama reports when it will unload the model, not when it loaded it.
    loaded: '—',
    state: m.unloads_in_seconds == null ? 'stays loaded' : m.unloads_in_seconds < 60 ? 'unloads soon' : `unloads in ${activityDuration(m.unloads_in_seconds)}`,
  }))
  const app = d.app.models.map((m, i) => ({
    key: `app:${i}:${m.name}`,
    name: m.name,
    where: `This app · ${m.device === 'Unknown' ? 'device unknown' : m.device}`,
    // An estimate for planning, so "about".
    size: m.size_bytes == null ? '—' : `about ${formatDecimalBytes(m.size_bytes)}`,
    loaded: m.loaded_seconds == null ? '—' : activityDuration(m.loaded_seconds),
    state: m.idle_seconds == null ? '—' : m.idle_seconds < 10 ? 'in use just now' : `idle ${activityDuration(m.idle_seconds)}`,
  }))
  return [...ollama, ...app]
}

export function gpuLine(g: LoadedModels['gpu']): string {
  if (g.state !== 'ok' || g.total_bytes == null || g.used_bytes == null || g.free_bytes == null) {
    return 'GPU info unavailable.'
  }
  return `${g.name ?? 'GPU'}: ${formatDecimalBytes(g.used_bytes)} used of ${formatDecimalBytes(g.total_bytes)} (${formatDecimalBytes(g.free_bytes)} free)`
}

/** RAM now, plus what Settings keeps free of it and of graphics memory. */
export function memoryLine(m: LoadedModels['memory']): string {
  const ram = m.ram.state === 'ok' && m.ram.total_bytes != null && m.ram.free_bytes != null
    ? `RAM: ${formatDecimalBytes(m.ram.free_bytes)} free of ${formatDecimalBytes(m.ram.total_bytes)}`
    : 'RAM info unavailable'
  const reserved = (name: string, k: LoadedModels['memory']['vram']) =>
    k.reserved_bytes > 0 ? `${formatDecimalBytes(k.reserved_bytes)} of ${name} kept free` : ''
  const kept = [reserved('graphics memory', m.vram), reserved('RAM', m.ram)].filter(Boolean)
  return kept.length ? `${ram}. ${kept.join(', ')}.` : `${ram}.`
}

/** Said when a reserve is set but that memory can't be read, so the setting does nothing. */
export function unreadableReserveNote(m: LoadedModels['memory']): string {
  const names = (['vram', 'ram'] as const)
    .filter((k) => m[k].reserved_bytes > 0 && m[k].state !== 'ok')
    .map((k) => (k === 'vram' ? 'graphics memory' : 'RAM'))
  return names.length ? `Can't read ${names.join(' or ')} here, so the keep-free setting is not enforced for it.` : ''
}

/** Free app models leaves Whisper loaded (freeing it while the app runs crashed it), so say so beside the button. */
export const whisperStaysNote = (d: LoadedModels) =>
  d.app.models.some((m) => m.kind === 'Whisper')
    ? 'Free app models leaves Whisper loaded: freeing it while Baihe runs can crash the app. Restarting Baihe frees it.'
    : ''

/** Whether Free app models has anything it would free. */
export const anythingToFree = (d: LoadedModels) => d.app.models.some((m) => m.kind !== 'Whisper')

export const llamaLine = (running: boolean) => `llama.cpp server: ${running ? 'running' : 'not found'}`

export function refreshedLine(iso: string): string {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? 'Last refreshed just now' : `Last refreshed ${d.toLocaleTimeString()}`
}

/** Said under the table while a GPU job runs: which model it uses is not tracked, so it is not put against a row. */
export const gpuJobLine = (seconds: number | null | undefined) =>
  seconds == null ? '' : `A GPU job has been running for ${activityDuration(seconds)}. Times reset when the app restarts.`

export const FREE_BUSY_NOTE = 'A transcription or other GPU job is running; freeing is paused until it finishes.'
