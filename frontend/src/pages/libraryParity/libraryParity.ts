import { humanize } from '../../components/labels'
import { countDramas, workspaceHref } from '../../components/libraryView'
import { plusUnpriced, unpricedCalls } from '../../helpText'
import type { ResourceReadings } from '../../types/diagnostics'
import type { LibraryDashboard, LibraryUsage } from '../../types/library'

// Parity L01/L04: the share of logged input tokens served from a provider's
// prompt cache.
export function cacheHitShare(u: Pick<LibraryUsage, 'input_tokens' | 'cache_read_tokens'>): number {
  return u.input_tokens ? (u.cache_read_tokens || 0) / u.input_tokens : 0
}

const percent = (share: number) => `${Math.round(share * 100)}%`

// A count the API left out reads as 0 rather than crashing the page.
const plural = (n: number | undefined, one: string) => `${(n ?? 0).toLocaleString()} ${one}${n === 1 ? '' : 's'}`

// Parity L01: "318 API calls · 30% cache hits"; the cache share only once
// input tokens have been logged.
export function usageLine(u: LibraryUsage): string {
  const parts = [plural(u.call_count, 'API call')]
  if (u.input_tokens) parts.push(`${percent(cacheHitShare(u))} cache hits`)
  return parts.join(' · ')
}

// Library header: "5 dramas · 2,875 of 4,210 lines translated · 1,335 left". The line count and
// the left-over show only while there are lines to count.
export function libraryHeadline(s: Pick<LibraryDashboard, 'total_dramas' | 'total_lines' | 'translated_lines'>): string {
  const parts = [countDramas(s.total_dramas)]
  if (s.total_lines) parts.push(`${s.translated_lines.toLocaleString()} of ${s.total_lines.toLocaleString()} lines translated`)
  if (s.total_lines > s.translated_lines) parts.push(`${(s.total_lines - s.translated_lines).toLocaleString()} left`)
  return parts.join(' · ')
}

// Summary of the folded usage details, or null when nothing was spent or
// called (an older payload may omit the usage object entirely).
export function usageSpent(u: LibraryUsage | undefined): string | null {
  if (!u || (!u.call_count && !u.estimated_cost_usd)) return null
  return `$${(u.estimated_cost_usd ?? 0).toFixed(2)} spent${plusUnpriced(u.unpriced_calls)}`
}

// "GPU memory 62% · 71 °C" from the resource monitor's last readings, or null when this PC has no
// readable GPU or nothing has been sampled yet (the monitor may be off).
export function gpuLine(r: ResourceReadings | undefined): string | null {
  if (!r || r.sampled_seconds_ago == null) return null
  const value = (name: string) => r.metrics.find((m) => m.name === name)?.value ?? null
  const memory = value('gpu_memory')
  const temp = value('gpu_temp')
  const parts = [
    memory == null ? null : `GPU memory ${Math.round(memory)}%`,
    temp == null ? null : `${Math.round(temp)} °C`,
  ].filter((p): p is string => p != null)
  return parts.length ? parts.join(' · ') : null
}

// Parity L01: "Transcribed 2 · Translated 1", in the API's order.
export function countsLine(counts: Record<string, number>, kind: 'status' | 'mediaType'): string {
  return Object.entries(counts ?? {}).map(([k, n]) => `${humanize(kind, k)} ${n}`).join(' · ')
}

// Token counts in a narrow row: 540000 -> "540k", 1250000 -> "1.3M".
export function compactCount(n: number): string {
  // The unit is picked after rounding, so 999,950 is "1M", not "1000k".
  if (n >= 999_500) return `${(n / 1_000_000).toFixed(n >= 9_950_000 ? 0 : 1).replace(/\.0$/, '')}M`
  if (n >= 1_000) return `${(n / 1_000).toFixed(n >= 9_950 ? 0 : 1).replace(/\.0$/, '')}k`
  return String(n)
}

// Parity L04: a free engine (or free tier) shows "$0.00 (free)", not a blank.
// A $0 title that used a hosted Ollama model was logged before those were billed,
// so it must not read as "free"; a plain Ollama title ran on this PC.
export function costLabel(
  usd: number, c?: { translation_engine?: string | null; cloud_call_count?: number; unpriced_calls?: number },
): string {
  if (usd !== 0) return `$${usd.toFixed(2)}${plusUnpriced(c?.unpriced_calls)}`
  if (c?.unpriced_calls) return unpricedCalls(c.unpriced_calls)
  if (c?.cloud_call_count) return '$0.00 (cloud, logged as free)'
  if (c?.translation_engine === 'ollama') return '$0.00 (on this PC)'
  return '$0.00 (free)'
}

// Parity L04: "540k in · 201k out · 30% cache hits · 212 calls".
export function costMeta(c: { input_tokens: number; output_tokens: number; cache_read_tokens: number; call_count: number }): string {
  return [
    `${compactCount(c.input_tokens)} in`,
    `${compactCount(c.output_tokens)} out`,
    `${percent(cacheHitShare(c))} cache hits`,
    plural(c.call_count, 'call'),
  ].join(' · ')
}

// Each series with a count per media type; a drama with no type is an audio
// drama (the original default). A one-title series is kept, so Library tools
// counts series the way the Library and the Series page do.
export function sharedSeries<S extends { dramas: { media_type: string | null }[] }>(items: S[]): (S & { types: Record<string, number> })[] {
  return items.map((s) => {
    const types: Record<string, number> = {}
    for (const d of s.dramas) {
      const t = d.media_type || 'audio_drama'
      types[t] = (types[t] ?? 0) + 1
    }
    return { ...s, types }
  })
}

// Parity L05: "14 shared characters · 1 glossary term".
export const sharedLine = (s: { character_count: number; glossary_term_count: number }) =>
  `${plural(s.character_count, 'shared character')} · ${plural(s.glossary_term_count, 'glossary term')}`

// Parity P03: create, then land on the new drama's Source stage with
// "Auto-fill metadata" open. The flag rides in the hash's query, which the
// router ignores; the auto-fill panel reads it once and drops it.
const AUTOFILL_FLAG = 'autofill'

export const autofillHref = (id: number) => `${workspaceHref(id, 'source')}?${AUTOFILL_FLAG}=1`

const splitHash = (hash: string) => {
  const i = hash.indexOf('?')
  return i < 0 ? [hash, ''] : [hash.slice(0, i), hash.slice(i + 1)]
}

export const wantsAutofill = (hash: string) => new URLSearchParams(splitHash(hash)[1]).get(AUTOFILL_FLAG) === '1'

export function withoutAutofill(hash: string): string {
  const [path, qs] = splitHash(hash)
  const params = new URLSearchParams(qs)
  params.delete(AUTOFILL_FLAG)
  const rest = params.toString()
  return rest ? `${path}?${rest}` : path
}
