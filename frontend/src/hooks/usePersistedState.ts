import { useCallback, useState } from 'react'

import type { StorageLike } from '../components/sectionStorage'
import { accountStorage, writeForAccount } from './useSession'

// Per-viewer conveniences (react-ui-guidelines rule 12) kept in localStorage as
// JSON under "baihe.pref.<key>". Storage may be missing or throw (private
// window, blocked site data); every access is wrapped and falls back.
export const PREF_KEY_PREFIX = 'baihe.pref.'

// What belongs to the person signed in rather than to the browser: forgotten when someone else signs in, and written only
// once it is known whose it is. A new key that names a title, a series, a run or anything typed belongs here.
export const ACCOUNT_KEYS: readonly string[] = [
  'baihe.run.', 'baihe.draft.',
  // Typed names, reading places, and pointers to the last person's own run, stream, series and titles.
  'baihe.pref.glossary.ui.', 'baihe.pref.makeSubtitles.run', 'baihe.pref.live.startedLink', 'baihe.pref.sources.lastSeries',
  'baihe.pref.sources.lastRead.', 'baihe.pref.sources.moveUndo.', 'baihe.pref.sources.readList.', 'baihe.pref.sources.readInfo.', 'baihe.pref.sources.importInto.', 'baihe.pref.manga.last.', 'baihe.pref.manga.view.', 'baihe.pref.review.at.',
  'baihe.pref.review.compare.cleared.', 'baihe.pref.source.optionsSaved.', 'baihe.pref.jobs.filters',
  // The Library's filters name authors, studios and tags from the account's own titles.
  'baihe.pref.library.filter.',
  // How a comic is shown is sent to the account that has none yet, and the others start translating it.
  'baihe.pref.comic.view.', 'baihe.pref.comic.chapters.', 'baihe.pref.comic.readTranslated', 'baihe.pref.comic.englishAsIRead.',
  // Sent to whichever account is signed in. The phone lists go together with their sync cursor (phoneTracked, phoneTrackedGone,
  // phoneReads, phoneSync): a cursor from another account would skip rows. The PC keeps each account's synced copy.
  'baihe.pref.readOnline.clearedAt', 'baihe.pref.watch.at', 'baihe.pref.watch.serverSeen.', 'baihe.pref.browse.phoneTracked', 'baihe.pref.browse.phoneReads', 'baihe.pref.browse.phoneSync',
]

const isAccountKey = (key: string): boolean => ACCOUNT_KEYS.some((k) => key.startsWith(k))

/** localStorage itself. Only the account's own bookkeeping may write through it; everything else uses browserStorage(). */
export function rawStorage(): Storage | null {
  try {
    return typeof window === 'undefined' ? null : window.localStorage
  } catch {
    return null
  }
}

/** localStorage, with the account's keys kept to the account: whichever helper writes one, it waits until it is known
 * whose it is, and reads back meanwhile. */
export function browserStorage(): Storage | null {
  const raw = rawStorage()
  if (!raw) return null
  return {
    get length() { return raw.length },
    key: (i) => raw.key(i),
    clear: () => raw.clear(),
    getItem: (key) => (isAccountKey(key) ? accountStorage : raw).getItem(key),
    setItem: (key, value) => (isAccountKey(key) ? writeForAccount(key, (s) => s?.setItem(key, value)) : raw.setItem(key, value)),
    removeItem: (key) => (isAccountKey(key) ? writeForAccount(key, (s) => s?.removeItem(key)) : raw.removeItem(key)),
  }
}

/** Turns what was stored into a T, or null when it is not one. */
export type PrefParser<T> = (raw: unknown) => T | null

export const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)

/**
 * The remembered value, or `fallback` when absent, unreadable or refused by `parse`. Without `parse` only
 * the typeof is checked, so anything with a shape of its own needs one.
 */
export function readPref<T>(storage: Pick<StorageLike, 'getItem'> | null, key: string, fallback: T, parse?: PrefParser<T>): T {
  if (!storage) return fallback
  try {
    const raw = storage.getItem(PREF_KEY_PREFIX + key)
    if (raw === null) return fallback
    const value = JSON.parse(raw) as unknown
    if (parse) return parse(value) ?? fallback
    return typeof value === typeof fallback && value !== null ? (value as T) : fallback
  } catch {
    return fallback
  }
}

/** Remember a value; false when storage is unavailable. */
export function writePref<T>(storage: StorageLike | null, key: string, value: T): boolean {
  if (!storage) return false
  try {
    storage.setItem(PREF_KEY_PREFIX + key, JSON.stringify(value))
    return true
  } catch {
    return false
  }
}

export function usePersistedState<T>(key: string, fallback: T, parse?: PrefParser<T>): [T, (value: T) => void] {
  const [value, setValue] = useState<T>(() => readPref(browserStorage(), key, fallback, parse))
  const set = useCallback(
    (next: T) => {
      setValue(next)
      writePref(browserStorage(), key, next)
    },
    [key],
  )
  return [value, set]
}
