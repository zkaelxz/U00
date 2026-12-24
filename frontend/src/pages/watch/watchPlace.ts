// Where the viewer is in each title: kept in this browser and on the server, under the account it was reached by.
import { keepaliveFetch } from '../../api/client'
import { readerApi } from '../../api/reader'
import { browserStorage, PREF_KEY_PREFIX, readPref, writePref } from '../../hooks/usePersistedState'
import { accountKnown, accountStorage, sendWhenKnown, writeForAccount } from '../../hooks/useSession'
import { hasMoved, positionKey, positionTimeKey, serverSeenKey, type SavedPlace } from './watchLogic'

// Where this tab last was in each title, and when it got there. Kept per tab, not in the browser's storage: every tab
// shares that, so a stale tab would take another tab's move for its own.
const tabPlaces = new Map<number, SavedPlace>()

type Reader = Pick<Storage, 'getItem'>

const keptAt = (id: number, store: Reader | null) => Number(readPref(store, positionTimeKey(id), 0)) || 0

/** The place kept in this browser. */
export const keptPlace = (id: number, store: Reader = accountStorage) =>
  ({ seconds: Number(readPref(store, positionKey(id), 0)) || 0, at: keptAt(id, store) || null })

/** The page of title `id` opened at `place`; without one, it has yet to settle where. */
export function openedAt(id: number, place: SavedPlace): void {
  tabPlaces.set(id, place)
}

export function forgetPlace(id: number): void {
  tabPlaces.delete(id)
}

function keep(id: number, seconds: number, at: number): void {
  writeForAccount(PREF_KEY_PREFIX + positionKey(id), (store) => {
    if (keptAt(id, store) > at) return // another tab has moved on since
    writePref(store, positionKey(id), seconds)
    writePref(store, positionTimeKey(id), at)
  }, { kind: 'own' })
}

/** The server's own place, as this browser last saw it. */
export function noteServerPlace(id: number, seconds: number): void {
  writeForAccount(PREF_KEY_PREFIX + serverSeenKey(id), (store) => void writePref(store, serverSeenKey(id), seconds), { kind: 'own' })
}

/** Keep the title's place in this browser and, with `toServer`, for the account; true when it was sent. */
export function savePlace(id: number, seconds: number, toServer = true): boolean {
  const last = tabPlaces.get(id)
  const moved = hasMoved(last, seconds)
  const at = moved ? Date.now() : (last?.at ?? 0)
  if (moved) tabPlaces.set(id, { seconds, at })
  // Until the account is known, a place nobody moved from may be another account's, read back from this browser.
  else if (!accountKnown() || keptAt(id, accountStorage) > at) return false
  keep(id, seconds, at)
  if (!toServer) return false
  const known = accountKnown()
  return sendWhenKnown(`watch.place.${id}`, () => {
    const store = browserStorage()
    if (keptAt(id, store) > at) return
    writePref(store, serverSeenKey(id), seconds)
    // The page may start over as soon as the account is confirmed; a save put off until then must outlive it.
    void readerApi.saveWatchPosition(id, seconds, at, known ? undefined : keepaliveFetch).catch(() => undefined)
  })
}

/** Watch opens title `id` here next. */
export const startWatchAt = (id: number, seconds: number): void => keep(id, seconds, Date.now())
