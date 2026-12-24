import { useCallback, useEffect, useRef, useState } from 'react'

import { hasStatus } from '../api/client'
import { browserSession } from '../api/sessionStore'
import { accountStorage, accountUnsure, writeForAccount } from './useSession'
import { useReattachJob } from './useReattachJob'
import { useStageDraft, type DraftStorage } from './useStageDraft'
import { ACCOUNT_KEYS, rawStorage } from './usePersistedState'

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

export function readStored<T>(storage: Pick<DraftStorage, 'getItem'> | null, key: string, valid: (v: unknown) => v is T): T | null {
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

export function removeByPrefix(storage: Storage | null, prefixes: readonly string[]): void {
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

/** Forget every stored result and the stage drafts; called when the person signs out, not when a session lapses. */
export function clearStoredRuns(storage: Storage | null = rawStorage()): void {
  removeByPrefix(storage, [RUN_KEY_PREFIX, 'baihe.draft.'])
}

// Parked line edits, undo handles and dismissed suggestions. The tab's other keys describe the device, not the person.
const ACCOUNT_SESSION = ['baihe.review.', 'baihe.watch.draft.', 'baihe.characters.']

// Whose copies a store holds. Kept in the store itself because signing in usually loads a fresh page, and in each store
// separately because another tab can hand localStorage to the next person while this tab still holds the last one's edits.
export const OWNER_KEY = 'baihe.accountOwner'
// With sign-in off /me carries no user id, yet the PC owner's copies must not pass to the first account to sign in later.
export const PC_OWNER = 'pc'
// Matches no account, so the next account to sign in clears again.
const NO_OWNER = 'none'
// The sign-in (signInMark) localStorage was last noted under. It tells a page opened while /me fails whether the store is
// its own person's, before any account has a name.
const SIGN_IN_KEY = 'baihe.accountSignIn'
const NO_TOKEN = 'off'

/** Tells one sign-in from another without keeping its token: a short digest (FNV-1a). */
export function signInMark(token: string | null): string {
  if (token === null) return NO_TOKEN
  let hash = 0x811c9dc5
  for (let i = 0; i < token.length; i += 1) hash = Math.imul(hash ^ token.charCodeAt(i), 0x01000193)
  // One width, so no mark is the start of another.
  return (hash >>> 0).toString(16).padStart(8, '0')
}

/** The stamp of an edit made under a sign-in no account is known for yet. */
export const unnamedStamp = (signIn: string): string => `signin:${signIn}`

/** The account behind a sign-in is known: its edits in this tab carry the account from here on, because the same person
 * may sign in again before they are offered back. */
function nameEdits(signIn: string, owner: string): void {
  const storage = browserSession()
  if (!storage || signIn === NO_TOKEN) return
  try {
    const keys = Array.from({ length: storage.length }, (_, i) => storage.key(i))
    for (const key of keys) {
      const text = key && ACCOUNT_SESSION.some((p) => key.startsWith(p)) ? storage.getItem(key) : null
      if (key && text?.includes(unnamedStamp(signIn))) storage.setItem(key, text.replaceAll(unnamedStamp(signIn), owner))
    }
  } catch {
    // Storage full or blocked: they keep the sign-in's stamp, which still holds until the next one.
  }
}

const accountStores = (): [Storage | null, readonly string[]][] => [
  [rawStorage(), ACCOUNT_KEYS],
  [browserSession(), ACCOUNT_SESSION],
]

function readNote(storage: Storage | null, key: string): string | null {
  try {
    return storage?.getItem(key) ?? null
  } catch {
    return null
  }
}

function writeNote(storage: Storage | null, key: string, note: string | null): void {
  try {
    if (note === null) storage?.removeItem(key)
    else storage?.setItem(key, note)
  } catch {
    // Storage full or blocked: the next page load tries again.
  }
}

const readOwner = (storage: Storage | null) => readNote(storage, OWNER_KEY)
const writeOwner = (storage: Storage | null, owner: string) => writeNote(storage, OWNER_KEY, owner)

const heldByOther = (storage: Storage | null, owner: string, signIn: string): boolean => {
  const noted = readOwner(storage)
  if (noted !== null) return noted !== owner
  const unnamed = readNote(storage, SIGN_IN_KEY)
  return unnamed !== null && unnamed !== signIn
}

/** Whose localStorage's copies were last noted to be; under another sign-in that no account was known for, no one's here. */
export function notedOwner(signIn: string): string | null {
  const storage = rawStorage()
  const unnamed = readNote(storage, SIGN_IN_KEY)
  return readOwner(storage) ?? (unnamed !== null && unnamed !== signIn ? NO_OWNER : null)
}

/** Are localStorage's copies `owner`'s? Undefined when nobody was noted. */
export function localCopiesOf(owner: string): boolean | undefined {
  const noted = readOwner(rawStorage())
  return noted === null ? undefined : noted === owner
}

/** Does this browser hold copies left by someone other than `owner`, signed in as `signIn`? False when it never noted
 * whose they are. */
export function holdsOthersCopies(owner: string, signIn: string): boolean {
  return accountStores().some(([storage]) => heldByOther(storage, owner, signIn))
}

/** Note that the browser's copies are `owner`'s from here on, first forgetting any that were someone else's. */
export function claimAccountStorage(owner: string, signIn: string): void {
  for (const [storage, prefixes] of accountStores()) {
    if (heldByOther(storage, owner, signIn)) removeByPrefix(storage, prefixes)
    writeOwner(storage, owner)
  }
  nameEdits(signIn, owner)
  // An account without a token cannot be told from a visitor who is not signed in.
  writeNote(rawStorage(), SIGN_IN_KEY, signIn === NO_TOKEN && owner !== PC_OWNER ? null : signIn)
}

/** May localStorage's copies be another sign-in's than `signIn`? Not when they were never noted as anyone's. */
export function mayBeOthers(signIn: string): boolean {
  const storage = rawStorage()
  const noted = readNote(storage, SIGN_IN_KEY)
  return noted === null ? readOwner(storage) !== null : noted !== signIn
}

/** May a page /me has not named an account for save to localStorage? Only when the store was last noted under the same
 * sign-in, or is nobody's: then it is noted as this sign-in's, so the next account to sign in doesn't get it. */
export function takesUnnamedSaves(signIn: string): boolean {
  if (mayBeOthers(signIn)) return false
  const storage = rawStorage()
  if (readNote(storage, SIGN_IN_KEY) === null) writeNote(storage, SIGN_IN_KEY, signIn)
  return true
}

function disown(storage: Storage | null): void {
  writeOwner(storage, NO_OWNER)
  writeNote(storage, SIGN_IN_KEY, null)
}

/** Copies nobody was noted for were left by someone unknown: they must not pass to the next account to sign in. */
export function disownUnnotedStorage(): void {
  for (const [storage] of accountStores()) if (readOwner(storage) === null) disown(storage)
}

/** The sign-in localStorage was noted under is over. Its token can still be read here, so without its note a page /me does
 * not answer for no longer takes the copies for its own. They stay with their account, if one was noted. */
export function endSignIn(): void {
  const storage = rawStorage()
  if (readNote(storage, SIGN_IN_KEY) === null) return
  if (readOwner(storage) === null) disown(storage)
  else writeNote(storage, SIGN_IN_KEY, null)
}

/**
 * Forget what the last person left in this browser, for when someone else signs in. More than clearStoredRuns, which
 * runs at Sign out: the same person may come back to their parked edits then. The page still open may
 * write some of it back before it goes, so the stores are left for the next page to clear again. A store noted
 * as `keepFor`'s is left as it is, and with `keepUnnoted` so is one never noted as anyone's.
 */
export function clearAccountStorage(keepFor?: string, keepUnnoted = false): void {
  for (const [storage, prefixes] of accountStores()) {
    const noted = readOwner(storage)
    if (noted === null ? keepUnnoted : noted === keepFor) continue
    removeByPrefix(storage, prefixes)
    disown(storage)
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
    const stored = k === null ? null : readStored(accountStorage, k, valid)
    return stored === null ? initial : revive ? revive(stored) : stored
  }
  const [state, setState] = useState<{ key: string | null; value: T; readUnsure?: boolean }>(() => ({ key, value: load(key), readUnsure: accountUnsure() }))
  // A different key (another title) reads its own copy; the old value never carries over.
  const value = state.key === key ? state.value : load(key)
  useEffect(() => {
    if (state.key !== key || key === null) return
    writeForAccount(RUN_KEY_PREFIX + key, (s) => {
      if (state.value === initial) removeStored(s, key)
      else writeStored(s, key, state.value, maxChars)
    }, { readUnsure: state.readUnsure })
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
