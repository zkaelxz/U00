/** Where focus goes in a PopoverMenu: arrow keys and type-ahead, kept apart from the DOM so they can be tested. */

export function menuStep(key: 'ArrowDown' | 'ArrowUp' | 'Home' | 'End', at: number, count: number): number | null {
  if (count === 0) return null
  if (key === 'Home') return 0
  if (key === 'End') return count - 1
  if (at < 0) return key === 'ArrowDown' ? 0 : count - 1
  return (at + (key === 'ArrowDown' ? 1 : -1) + count) % count
}

// The next item after the focused one whose label starts with what was typed; a repeated single letter cycles.
// A leading symbol ("▶ Play line") is skipped: nobody types it.
export function typeAheadIndex(labels: string[], at: number, typed: string): number | null {
  const want = typed.toLowerCase()
  const cycling = [...want].every((c) => c === want[0])
  const prefix = cycling ? want[0] : want
  // A fresh prefix may match the focused item itself; cycling one letter starts after it.
  const start = cycling ? at + 1 : Math.max(at, 0)
  for (let i = 0; i < labels.length; i++) {
    const j = (start + i) % labels.length
    if (labels[j].replace(/^[^\p{L}\p{N}]+/u, '').toLowerCase().startsWith(prefix)) return j
  }
  return null
}
