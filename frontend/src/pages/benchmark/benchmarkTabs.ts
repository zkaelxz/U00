// The Benchmark Lab sections, listed down the left. "#/benchmark?tab=runs" opens one; a Model health
// compare link (?compare=) opens Run a benchmark, where the prefilled engines are.
import type { BenchSectionId } from './benchmarkHelp'

export type BenchmarkTab = BenchSectionId | 'quality' | 'add'

// `group` heads a run of the list on a wide screen; the Golden sets section's own title is still "Golden sets".
export const BENCHMARK_TABS: { id: BenchmarkTab; label: string; short?: string; pcOnly?: boolean; group?: string }[] = [
  { id: 'sets', label: 'Sets', group: 'Golden sets' },
  // Every part of it is a PC-only form, so another device would get an empty pane.
  { id: 'add', label: 'Add cases', pcOnly: true, group: 'Golden sets' },
  { id: 'run', label: 'Run a benchmark', short: 'Run', group: 'Run' },
  { id: 'sweep', label: 'Settings sweep', short: 'Sweep', group: 'Run' },
  { id: 'tsweep', label: 'Translation sweep', group: 'Run' },
  { id: 'reeval', label: 'Model re-evaluation', short: 'Re-evaluate', group: 'Run' },
  { id: 'runs', label: 'Runs and averages', short: 'Runs', group: 'Results' },
  { id: 'quality', label: 'Release check', short: 'Release', group: 'Results' },
]

export const isBenchmarkTab = (v: unknown): v is BenchmarkTab => BENCHMARK_TABS.some((t) => t.id === v)
