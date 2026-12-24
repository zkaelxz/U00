/** What the Library keeps for this tab so that coming back shows the same titles: the typed search and the Show more count. */
import { browserSession } from '../api/sessionStore'
import { isRecord } from '../hooks/usePersistedState'
import type { Shown } from '../hooks/useShowMore'

const KEY = 'baihe.library.place'

export type LibraryPlace = { user: number | null; search: string; shown?: Shown }

/** The place kept for this person; another account in the same tab starts clean. */
export function readPlace(user: number | null): LibraryPlace {
  const fresh = { user, search: '' }
  try {
    const raw = JSON.parse(browserSession()?.getItem(KEY) ?? 'null') as unknown
    if (!isRecord(raw) || raw.user !== user || typeof raw.search !== 'string') return fresh
    const shown = raw.shown
    return {
      user,
      search: raw.search,
      shown: isRecord(shown) && typeof shown.key === 'string' && typeof shown.limit === 'number' ? { key: shown.key, limit: shown.limit } : undefined,
    }
  } catch {
    return fresh
  }
}

export function writePlace(user: number | null, change: Partial<Omit<LibraryPlace, 'user'>>): void {
  try {
    browserSession()?.setItem(KEY, JSON.stringify({ ...readPlace(user), ...change }))
  } catch {
    // Blocked or full storage only loses the place.
  }
}
