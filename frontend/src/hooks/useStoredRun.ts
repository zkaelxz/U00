import { useCallback, useEffect, useRef, useState } from 'react'

import { hasStatus } from '../api/client'
import { browserSession } from '../api/sessionStore'
import { accountUnsure, saveWhenAllowed } from './useSession'
import { useReattachJob } from './useReattachJob'
import { useStageDraft, type DraftStorage } from './useStageDraft'
import { browserStorage } from './usePersistedState'

/*
 * Results and forms that survive leaving a page and coming back.
 *
 * useStoredRun covers a per-title panel that runs a (paid or long) background job:
 *   - reattaches to the job still running server-side (fixed per-drama job id),
 *   - fetches the result the server kept for the title and hands it to onResult,
 *   - remembers the form in the stage draft store (useStageDraft).
 * useStoredState covers what has no job or title behind it (a
 * Reader tool's last result, the quick-translate text): a value kept in the browser.
 *
 * The browser copy is localStorage "baihe.run.<key>", JSON envelope { v, value }; a
 * different `v` reads as nothing, so a shape change bumps RUN_VERSION. Values over
 * `maxChars` are not stored (and drop the older copy, so a stale one never comes
 * back). Storage may be missing or throw: every access is wrapped and the page
 * works without it. clearStoredRuns() runs at sign-out, so the next person on this
 * browser doesn't see the last one's answers.
 */

export const RUN_KEY_PREFIX = 'baihe.run.'
export const RUN_VERSION = 1
const DEFAULT_MAX_CHARS = 100_000

export function readStored<T>(storage: DraftStorage | null, key: string, valid: (v: unknown) => v is T): T | null {
  if (!storage) return null
  try {
    const raw = storage.getItem(RUN_KEY_PREFIX + key)
    if (raw === null) return null
    const env: unknown = JSON.parse(raw)
    if (typeof env !== 'object' || env === null || (env as { v?: unknown }).v !== RUN_VERSION) return null
    const value = (env as { value?: unknown }).value
    return valid(value) ? value : null
  } catch {
    return null
  }
}

/** Remember a value; false when it is too big or storage is unavailable (the older copy is dropped either way). */
export function writeStored(storage: DraftStorage | null, key: string, value: unknown, maxChars = DEFAULT_MAX_CHARS): boolean {
  if (!storage) return false
  try {
    const text = JSON.stringify({ v: RUN_VERSION, value })
    if (text.length > maxChars) {
      storage.removeItem(RUN_KEY_PREFIX + key)
      return false
    }
    storage.setItem(RUN_KEY_PREFIX + key, text)
    return true
  } catch {
    return false
  }
}

export function removeStored(storage: DraftStorage | null, key: string): void {
  try {
    storage?.removeItem(RUN_KEY_PREFIX + key)
  } catch {
    // Nothing to remove from a store that cannot be read.
  }
}

function removeByPrefix(storage: Storage | null, prefixes: readonly string[]): void {
  if (!storage) return
  try {
    const keys: string[] = []
    for (let i = 0; i < storage.length; i++) {
      const k = storage.key(i)
      if (k && prefixes.some((p) => k.startsWith(p))) keys.push(k)
    }
    keys.forEach((k) => storage.removeItem(k))
  } catch {
    // Blocked storage holds nothing of ours.
  }
}

/** Forget every stored result and the stage drafts; called when the person signs out. */
export function clearStoredRuns(storage: Storage | null = browserStorage()): void {
  removeByPrefix(storage, [RUN_KEY_PREFIX, 'baihe.draft.'])
}

const ACCOUNT_LOCAL = [
  // Typed names, reading places, and pointers to the last person's own run, stream and series.
  'baihe.pref.glossary.ui.', 'baihe.pref.makeSubtitles.run', 'baihe.pref.live.startedLink', 'baihe.pref.sources.lastSeries',
  'baihe.pref.sources.lastRead.', 'baihe.pref.sources.moveUndo.', 'baihe.pref.manga.last.', 'baihe.pref.review.at.',
  // Sent to whichever account is signed in. The phone lists go together with their sync cursor (phoneTracked, phoneTrackedGone,
  // phoneReads, phoneSync): a cursor from another account would skip rows. The PC keeps each account's synced copy.
  'baihe.pref.watch.at', 'baihe.pref.watch.serverSeen.', 'baihe.pref.browse.phoneTracked', 'baihe.pref.browse.phoneReads', 'baihe.pref.browse.phoneSync',
]
// Parked line edits, undo handles and dismissed suggestions. The tab's other keys describe the device, not the person.
const ACCOUNT_SESSION = ['baihe.review.', 'baihe.watch.draft.', 'baihe.characters.']

// Whose copies a store holds. Kept in the store itself because signing in usually loads a fresh page, and in each store
// separately because another tab can hand localStorage to the next person while this tab still holds the last one's edits.
export const OWNER_KEY = 'baihe.accountOwner'
// Matches no account, so the next account to sign in clears again.
const NO_OWNER = 'none'

const accountStores = (): [Storage | null, readonly string[]][] => [
  [browserStorage(), [RUN_KEY_PREFIX, 'baihe.draft.', ...ACCOUNT_LOCAL]],
  [browserSession(), ACCOUNT_SESSION],
]

function readOwner(storage: Storage | null): string | null {
  try {
    return storage?.getItem(OWNER_KEY) ?? null
  } catch {
    return null
  }
}

function writeOwner(storage: Storage | null, owner: string): void {
  try {
    storage?.setItem(OWNER_KEY, owner)
  } catch {
    // Storage full or blocked: the next page load tries again.
  }
}

const heldByOther = (storage: Storage | null, owner: string): boolean => {
  const noted = readOwner(storage)
  return noted !== null && noted !== owner
}

/** Does this browser hold copies left by someone other than `owner`? False when it never noted whose they are. */
export function holdsOthersCopies(owner: string): boolean {
  return accountStores().some(([storage]) => heldByOther(storage, owner))
}

/** Note that the browser's copies are `owner`'s from here on, first forgetting any that were someone else's. */
export function claimAccountStorage(owner: string): void {
  for (const [storage, prefixes] of accountStores()) {
    if (heldByOther(storage, owner)) removeByPrefix(storage, prefixes)
    writeOwner(storage, owner)
  }
}

/** Copies nobody was noted for were left by someone unknown: they must not pass to the next account to sign in. */
export function disownUnnotedStorage(): void {
  for (const [storage] of accountStores()) if (readOwner(storage) === null) writeOwner(storage, NO_OWNER)
}

/**
 * Forget what the last person left in this browser, for when someone else signs in. More than clearStoredRuns, which
 * also runs when a session expires: the same person may come back to their parked edits then. The page still open may
 * write some of it back before it goes, so the stores are left for the next page to clear again. A store noted
 * as `keepFor`'s is left as it is, and with `keepUnnoted` so is one never noted as anyone's.
 */
export function clearAccountStorage(keepFor?: string, keepUnnoted = false): void {
  for (const [storage, prefixes] of accountStores()) {
    const noted = readOwner(storage)
    if (noted === null ? keepUnnoted : noted === keepFor) continue
    removeByPrefix(storage, prefixes)
    writeOwner(storage, NO_OWNER)
  }
}

/**
 * A value kept in the browser under `key` (null key: not kept). `initial` means
 * "nothing": it is not stored, and storing it again forgets the older copy.
 * The setter takes a value or an updater, like useState. `revive` fixes up what was
 * read (e.g. a request that was still running when the page closed).
 */
export function useStoredState<T>(
  key: string | null,
  initial: T,
  valid: (v: unknown) => v is T,
  { maxChars = DEFAULT_MAX_CHARS, revive }: { maxChars?: number; revive?: (v: T) => T } = {},
): [T, (next: T | ((cur: T) => T)) => void] {
  const load = (k: string | null): T => {
    const stored = k === null ? null : readStored(browserStorage(), k, valid)
    return stored === null ? initial : revive ? revive(stored) : stored
  }
  const [state, setState] = useState<{ key: string | null; value: T; readUnsure?: boolean }>(() => ({ key, value: load(key), readUnsure: accountUnsure() }))
  // A different key (another title) reads its own copy; the old value never carries over.
  const value = state.key === key ? state.value : load(key)
  useEffect(() => {
    if (state.key !== key || key === null) return
    saveWhenAllowed(RUN_KEY_PREFIX + key, () => {
      if (state.value === initial) removeStored(browserStorage(), key)
      else writeStored(browserStorage(), key, state.value, maxChars)
    }, state.readUnsure)
  }, [state, key, initial, maxChars])
  const valueRef = useRef(value)
  useEffect(() => {
    valueRef.current = value
  })
  const set = useCallback(
    (next: T | ((cur: T) => T)) => {
      const v = typeof next === 'function' ? (next as (c: T) => T)(valueRef.current) : next
      valueRef.current = v
      // An edit of what was read while unsure still holds that text.
      setState((cur) => ({ key, value: v, readUnsure: cur.key === key ? cur.readUnsure : accountUnsure() }))
    },
    [key],
  )
  return [value, set]
}

// Framework-free (testable without a DOM): reads the stored result once and hands it
// on unless cancelled; a 404 is "none yet", not an error. Returns the cancel function.
export function loadStoredResult<R>(
  dramaId: number,
  h: { fetchResult: (id: number) => Promise<R>; onResult: (r: R) => void; onError?: (e: unknown) => void },
): () => void {
  let cancelled = false
  h.fetchResult(dramaId).then(
    (r) => !cancelled && h.onResult(r),
    (e: unknown) => {
      if (cancelled || (hasStatus(e, 404))) return
      h.onError?.(e)
    },
  )
  return () => {
    cancelled = true
  }
}

interface StoredRunOptions<R, D extends object> {
  dramaId: number
  // Names the form draft ("baihe.draft.<dramaId>.<kind>").
  kind: string
  // The panel's fixed per-drama job ids (what useReattachJob gets).
  jobIds: readonly string[]
  adopt: (id: string) => void
  // Reads the result the server keeps for the title; a 404 means there is none.
  // `draft` is the remembered form, for results the server keys by the form (mode, model).
  fetchResult: (dramaId: number, draft: Partial<D>) => Promise<R>
  // Gets the stored result once on mount. A run the panel started meanwhile
  // must win: use setResult((cur) => cur ?? r).
  onResult: (result: R) => void
  onError?: (e: unknown) => void
  draftShape: D
}

export function useStoredRun<R, D extends object>(opts: StoredRunOptions<R, D>) {
  const { dramaId, kind, jobIds, adopt, draftShape } = opts
  useReattachJob(jobIds, adopt)
  const stage = useStageDraft(dramaId, kind, draftShape)
  const latest = useRef(opts)
  const draftRef = useRef(stage.draft)
  useEffect(() => {
    latest.current = opts
    draftRef.current = stage.draft
  })
  useEffect(
    () =>
      loadStoredResult(dramaId, {
        fetchResult: (id) => latest.current.fetchResult(id, draftRef.current),
        onResult: (r) => latest.current.onResult(r),
        onError: (e) => latest.current.onError?.(e),
      }),
    // Once per title: the draft and callbacks are read through refs, and `draftShape` is usually a fresh literal.
    [dramaId],
  )
  return stage
}
