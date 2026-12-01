// How the Following shelf is filtered, sorted and drawn: kept per viewer, applied to the PC's list and the phone's own.
import { usePersistedState } from '../../hooks/usePersistedState'

export type FollowSort = 'alpha' | 'lastread' | 'unread' | 'added' | 'random'
export type FollowMode = 'compact' | 'comfortable' | 'cover' | 'list'

export interface FollowView {
  onlyUnread: boolean
  onlyStarted: boolean
  sort: FollowSort
  desc: boolean
  mode: FollowMode
  /** Covers per row; 0 lets the width decide. */
  cols: 0 | 2 | 3 | 4
  showUnread: boolean
  showContinue: boolean
  /** Changes when Random is tapped again, so the shuffle is the same until asked for another. */
  seed: number
}

export const DEFAULT_VIEW: FollowView = { onlyUnread: false, onlyStarted: false, sort: 'unread', desc: true, mode: 'comfortable', cols: 0, showUnread: true, showContinue: true, seed: 1 }

export const SORTS: { id: FollowSort; label: string }[] = [
  { id: 'alpha', label: 'Alphabetically' },
  { id: 'lastread', label: 'Last read' },
  { id: 'unread', label: 'Number of unread chapters' },
  { id: 'added', label: 'Date added' },
  { id: 'random', label: 'Random' },
]

export const MODES: { id: FollowMode; label: string }[] = [
  { id: 'compact', label: 'Compact grid' },
  { id: 'comfortable', label: 'Comfortable grid' },
  { id: 'cover', label: 'Cover-only grid' },
  { id: 'list', label: 'List' },
]

export interface FollowItem {
  title: string
  unread: number
  /** True once a chapter has been opened. */
  started: boolean
  /** Position in the order the series were followed. */
  order: number
  /** When a chapter was last read, or 0. Optional: the PC's list does not know. */
  lastRead?: number
}

// A small seeded generator, so a shuffle holds still between redraws.
function shuffleKey(order: number, seed: number): number {
  let x = (order + 1) * 2654435761 + seed * 40503
  x = (x ^ (x >>> 15)) >>> 0
  return x
}

export function applyView<T extends FollowItem>(items: T[], view: FollowView, query: string): T[] {
  const q = query.trim().toLowerCase()
  const kept = items.filter((i) => (!q || i.title.toLowerCase().includes(q)) && (!view.onlyUnread || i.unread > 0) && (!view.onlyStarted || i.started))
  const sign = view.desc ? -1 : 1
  const by: Record<FollowSort, (a: T, b: T) => number> = {
    alpha: (a, b) => a.title.localeCompare(b.title) * sign,
    lastread: (a, b) => ((a.lastRead ?? 0) - (b.lastRead ?? 0)) * sign || a.title.localeCompare(b.title),
    unread: (a, b) => (a.unread - b.unread) * sign || a.title.localeCompare(b.title),
    added: (a, b) => (a.order - b.order) * sign,
    random: (a, b) => shuffleKey(a.order, view.seed) - shuffleKey(b.order, view.seed),
  }
  return kept.slice().sort(by[view.sort])
}

export function useFollowView(): [FollowView, (next: FollowView) => void] {
  const [stored, setStored] = usePersistedState<Partial<FollowView>>('following.view', {})
  return [{ ...DEFAULT_VIEW, ...stored }, setStored]
}
