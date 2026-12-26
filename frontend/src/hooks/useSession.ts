/*
 * useSession(): who is signed in, and which screen App shows.
 * A module store (like api/pcOnly.ts), so no provider is needed; the first
 * caller triggers one GET /api/auth/me per page load.
 *
 *   loading      /me has not answered: App shows "Connecting…".
 *   ready        /me answered. auth_enabled && !signed_in -> Login page only.
 *   unavailable  /me failed (API down or restarting): the app renders, routes
 *                still enforce, and /me is retried with capped backoff until
 *                it answers, so one blip doesn't last the whole page load.
 *                Where the browser's copies may be someone else's, /me gets a
 *                few seconds first, and the app then opens without them.
 *
 * Any 401 from any call (api/client.ts onUnauthorized) marks the session
 * signed out. App shows the Login page, or, if the app was already on screen,
 * a sign-in overlay above it so unsaved drafts stay mounted. Sign out always
 * shows the Login page and forgets the stored answers and drafts (clearStoredRuns), so
 * nothing stays behind on a shared device. A session that only lapsed keeps them for the
 * same person; anyone else signing in clears them (claimAccountStorage). The overlay lifts
 * only for the person who was signed in; for anyone else the page starts over.
 * Another tab can change the account too, so a tab asks /me again when it is shown
 * and when the browser's copies change owner (ownerChanged) or a save finds that
 * someone signed in since (noticeNewSignIn). accountKnown() and
 * accountWritesBlocked() tell saves that run on their own whether they may go ahead. Saves that must wait go through
 * writeForAccount() (the browser's copies) and sendWhenKnown() (the server's): held here, they run once /me confirms
 * the person and are dropped for anyone else.
 */
import { useEffect, useSyncExternalStore } from 'react'

import { logout as apiLogout, me as apiMe, type AuthMe } from '../api/auth'
import type { PcMode } from '../api/pcOnly'
import { onUnauthorized, hasStatus, keepaliveFetch, readCsrfToken } from '../api/client'
import { PREF_KEY_PREFIX, rawStorage, readPref, writePref, type PrefParser } from './usePersistedState'
import {
  claimAccountStorage, clearAccountStorage, clearStoredRuns, disownUnnotedStorage, endSignIn, holdsOthersCopies, localCopiesOf, mayBeOthers, notedOwner, OWNER_KEY, PC_OWNER, signInMark, takesUnnamedSaves, unnamedStamp,
} from './useStoredRun'

export type SessionState =
  | { status: 'loading' }
  // expired: signed out by a 401 while the app was on screen, not by Sign out.
  | { status: 'ready'; me: AuthMe; expired?: boolean }
  | { status: 'unavailable' }

type GateView = 'connecting' | 'login' | 'app'

let state: SessionState = { status: 'loading' }
const listeners = new Set<() => void>()

const notify = () => listeners.forEach((l) => l())

function set(next: SessionState) {
  if (pageOwner === null && gateView(state) === 'app' && gateView(next) === 'login') {
    leftUnknown = true
    // Signing in on the Login page loads a fresh page, which has only the stores' own notes to go by.
    disownUnnotedStorage()
  }
  if (gateView(next) === 'login') endSignIn()
  state = next
  notify()
  settleHeld()
}

export function getSession(): SessionState {
  return state
}

export function subscribeSession(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

/** Which screen App shows for a session state. */
export function gateView(s: SessionState): GateView {
  if (s.status === 'loading') return 'connecting'
  if (s.status === 'ready' && s.me.auth_enabled && !s.me.signed_in) return 'login'
  return 'app'
}

/** The signed-in user to show in the header menu, or null (auth off, signed out, unknown). */
export function menuUser(s: SessionState): AuthMe['user'] {
  if (s.status !== 'ready' || !s.me.auth_enabled || !s.me.signed_in) return null
  return s.me.user
}

/** May cancel anyone's job: auth off, the PC owner, or an admin (at the PC or away). */
export function cancelsAnyJob(s: SessionState): boolean {
  if (s.status !== 'ready') return false
  return !s.me.auth_enabled || !!s.me.user?.is_local_owner || !!menuUser(s)?.is_admin
}

/** A signed-in member (not an admin, not the PC owner): their title settings are picked for them, so
 * the genre-guidance and she/her toggles are left out of their view. UX only; the title keeps its saved values. */
export function isMember(s: SessionState): boolean {
  const u = menuUser(s)
  return !!u && !u.is_admin && !u.is_local_owner
}

/** Whose engine and model the app picks (owner decision 2026-11-24): a member's anywhere ('member', no way
 * to change it), and anyone's on another device ('away', who may open the options). null: the PC owner or an
 * admin at the PC, who keep every picker. UX only; the server checks whatever engine is sent. */
export function pickedForYou(s: SessionState, pc: PcMode): 'member' | 'away' | null {
  if (isMember(s)) return 'member'
  return pc === 'remote' && !!menuUser(s) ? 'away' : null
}

export const REMOTE_ADMIN_NOTE = 'Changing other people’s items is done on the main PC.'

/** An admin signed in on the household (internet) address. They see everyone's items, but the
 * server strips admin.library and the other admin writes and the override there. */
export function isRemoteAdmin(s: SessionState): boolean {
  const u = menuUser(s)
  return s.status === 'ready' && !!u && u.is_admin && !u.is_local_owner && !s.me.permissions.includes('admin.library')
}

/** Does the server let this session read the admin settings? True when /me is unavailable or
 * auth is off, so a blip never hides them; the server still decides. */
export function canReadSettings(s: SessionState): boolean {
  if (s.status !== 'ready' || !s.me.auth_enabled || !s.me.signed_in) return true
  return s.me.permissions.includes('admin.settings')
}

/** Does this session hold `sources.import`? Optimistic like canReadSettings; the server still decides. */
export function canImportSources(s: SessionState): boolean {
  if (s.status !== 'ready' || !s.me.auth_enabled || !s.me.signed_in) return true
  return s.me.permissions.includes('sources.import')
}

/** Does this session hold `system.update`? Optimistic like useHolds: with /me unavailable or auth off the
 * server still decides. */
export function canUpdateApp(s: SessionState): boolean {
  if (s.status !== 'ready' || !s.me.auth_enabled) return true
  return s.me.permissions.includes('system.update')
}

/** Offer Sign out? With a signed-in user, and while /me is unavailable: the
 * session cookie may still be good, and the person must be able to end it. */
export function canSignOut(s: SessionState): boolean {
  return menuUser(s) !== null || s.status === 'unavailable'
}

/** True when a 401 signed this tab out mid-visit: App keeps the app mounted under a sign-in overlay. */
export function sessionExpired(s: SessionState): boolean {
  return s.status === 'ready' && !!s.expired && gateView(s) === 'login'
}

/** The server said 401 (or the user signed out): show the Login page. */
export function markSignedOut(expired = false): void {
  const prev = state.status === 'ready' ? state.me : null
  // A signed-out app keeps polling behind the overlay; each 401 must not re-render it.
  // Sign out still goes through, so the Login page replaces the overlay.
  if (expired && prev && prev.auth_enabled && !prev.signed_in) return
  set({
    status: 'ready',
    expired: expired && gateView(state) === 'app',
    me: {
      // A 401 only happens with auth on.
      auth_enabled: true,
      signed_in: false,
      sign_in_configured: prev?.sign_in_configured ?? true,
      zone: prev?.zone ?? null,
      user: null,
      permissions: [],
    },
  })
}

// The one place the app learns the session is gone. A lapse is not a sign-out: what the person typed stays for them.
onUnauthorized(() => {
  // A call can be refused before the app shows, when set() does not do this yet.
  disownUnnotedStorage()
  markSignedOut(true)
})

function identityOf(me: AuthMe): string | null {
  if (!me.auth_enabled) return PC_OWNER
  return me.signed_in && me.user?.id != null ? String(me.user.id) : null
}

// Whose data the page holds (null: not known). Kept through a sign-out, which empties the session's user.
let pageOwner: string | null = null
// The browser's copies changed hands in another tab, and /me has not yet said who is signed in now.
let identityInDoubt = false
// The app was on screen for someone /me never named, so whoever signs in next cannot be matched to it.
let leftUnknown = false
// Whose the browser's copies were when the app was shown without an answer from /me: what the page read then. Another tab
// may have cleared them and noted its own person by the time /me answers here.
let ownerRead: string | null = null
// The app was shown without an answer from /me while those copies may have been someone else's, so the page is not shown
// them. Settled when it opens: a page that has been working on its own copies must not lose sight of them later.
let copiesHidden = false
// The sign-in this page belongs to. The server sets a new token at every sign-in and all tabs can read it, so a
// different one means someone signed in since, before any tab has said who.
let signInSeen: string | null = null
// Counts the moments after which a /me answer already on its way may describe the previous account.
let generation = 0

let startingOver = false
// How many times the sign-in overlay has lifted. The app stays mounted under it, so nothing else restarts a reader.
let signIns = 0

/** A save that is about to run finds out here that someone signed in in another tab. */
function noticeNewSignIn(): void {
  if (!startingOver && !identityInDoubt && gateView(state) === 'app' && readCsrfToken() !== signInSeen) void doubt()
}

const known = () =>
  state.status === 'ready' && gateView(state) === 'app' && !identityInDoubt && !startingOver

/** /me has said whose page this is. What the browser holds is sent to the account only then. */
export function accountKnown(): boolean {
  noticeNewSignIn()
  return known()
}

/** The page may no longer belong to whoever is signed in: keep its saves out of the browser too. Not while /me is
 * merely unavailable, so an outage doesn't cost the same person their place. */
export function accountWritesBlocked(): boolean {
  noticeNewSignIn()
  return accountUnsure()
}

/** accountWritesBlocked() for a render: what is read from the browser now may be someone else's. */
export function accountUnsure(): boolean {
  return sessionExpired(state) || identityInDoubt || startingOver
}

// An edit kept in the tab carries this stamp, because the tab's own note says whose the copies already in it are, not
// who is using a page /me has not answered for yet.
/** Who an edit parked now was made by: the account, or before /me names it, this sign-in. Undefined before the app shows. */
export function editStamp(): string | undefined {
  if (state.status === 'loading') return undefined
  return pageOwner ?? unnamedStamp(signInMark(signInSeen))
}

/** Was an edit with this stamp made by the person /me confirmed? One without a stamp is from before stamps, when only
 * the tab's note told. */
export function isOwnEdit(stamp: unknown): boolean {
  return stamp === undefined || (pageOwner !== null && stamp === pageOwner) || stamp === unnamedStamp(signInMark(signInSeen))
}

// Pages react to leaving by asking to stay or by parking the open edit again; neither may happen when starting over.
// Listening from load, because browsers may run window listeners for these in the order they were added.
if (typeof window !== 'undefined') {
  for (const type of ['beforeunload', 'pagehide', 'visibilitychange']) {
    window.addEventListener(type, (e) => {
      if (startingOver) e.stopImmediatePropagation()
    }, { capture: true })
  }
}

/**
 * How a held save stands to what was in the browser when it was made.
 * 'copy': built on what was read there. It gives way to a newer copy, and goes when that was another account's.
 * 'own': only what the person just did, so it holds wherever it lands.
 * 'step': like 'own', but a change to a list: held steps are all kept and made in order on the list that is there then.
 */
type SaveKind = 'copy' | 'own' | 'step'

interface HeldSave {
  save: () => void
  // What the page could read under the key when the save was put off.
  was: string | null
  kind: SaveKind
  // What the save would have stored, by key, for the page to read back meanwhile.
  shown: Map<string, string | null>
}

// Saves put off until it is known whose they are, by localStorage key (or a name of its own for a request): only the last
// one for a key counts, except steps.
const held = new Map<string, HeldSave>()

function readRaw(key: string): string | null {
  try {
    return rawStorage()?.getItem(key) ?? null
  } catch {
    return null
  }
}

/** Run a save of localStorage `key` now, or once /me confirms the same person; for anyone else it is dropped. True when
 * it ran. While /me fails it runs only in a store that is this sign-in's.
 * `readUnsure`: the value started from what was read while accountUnsure(), so it is not put off either. */
export function saveWhenAllowed(key: string, save: () => void, readUnsure = false, kind: SaveKind = 'copy'): boolean {
  // The pages close after the sign-out, and nothing can say whose this was.
  if (leftUnknown) return false
  if (accountWritesBlocked()) {
    if (!readUnsure) held.set(key, { save, was: readRaw(key), kind, shown: new Map() })
    return false
  }
  if (state.status === 'unavailable' && (copiesHidden || !takesUnnamedSaves(signInMark(signInSeen)))) {
    held.set(key, { save, was: copiesHidden ? null : readRaw(key), kind, shown: new Map() })
    return false
  }
  held.delete(key)
  save()
  return true
}

/** May what the browser holds be another account's? A page /me has not answered for can only go by the sign-in. */
export function copiesInDoubt(): boolean {
  return accountUnsure() || (state.status === 'unavailable' && !takesUnnamedSaves(signInMark(signInSeen)))
}

/** The browser's copies as this page should see them: with its own held saves in place. */
export const accountStorage = {
  getItem(key: string): string | null {
    for (const { shown } of held.values()) if (shown.has(key)) return shown.get(key) ?? null
    // Another tab has handed the store to someone else.
    if (copiesHidden || (pageOwner !== null && localCopiesOf(pageOwner) === false)) return null
    return readRaw(key)
  },
}

type AccountStore = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>

/** saveWhenAllowed() for a write that names its store: while it is held, accountStorage shows what it will leave. */
export function writeForAccount(
  key: string, write: (store: AccountStore | null) => void, { readUnsure = false, kind = 'copy' }: { readUnsure?: boolean; kind?: SaveKind } = {},
): void {
  const before = kind === 'step' ? held.get(key) : undefined
  const save = () => {
    before?.save()
    write(rawStorage())
  }
  if (saveWhenAllowed(key, save, readUnsure, kind) || readUnsure || leftUnknown) return
  const shown = before?.shown ?? new Map<string, string | null>()
  held.get(key)!.shown = shown
  write({
    getItem: accountStorage.getItem,
    setItem: (k, v) => void shown.set(k, v),
    removeItem: (k) => void shown.set(k, null),
  })
}

/** Change a stored list that belongs to the account; returns it as changed. `change` may run again later, on another
 * list, so it must not read the clock or build on the list the page shows. */
export function changeAccountPref<T>(key: string, fallback: T, parse: PrefParser<T>, change: (now: T) => T): T {
  let changed = fallback
  writeForAccount(PREF_KEY_PREFIX + key, (store) => {
    changed = change(readPref(store, key, fallback, parse))
    writePref(store, key, changed)
  }, { kind: 'step' })
  return changed
}

/** Send a save that runs on its own to the server now, or once /me confirms the person; for anyone else it is dropped.
 * True when it was sent. Only the last one put off under `name` counts. `send` gets a fetch to use when it was put off:
 * the page may start over as soon as the account is confirmed, and the request must outlive it. */
export function sendWhenKnown(name: string, send: (f?: typeof keepaliveFetch) => void): boolean {
  const key = `send:${name}`
  if (!accountKnown()) {
    held.set(key, { save: () => send(keepaliveFetch), was: null, kind: 'own', shown: new Map() })
    return false
  }
  held.delete(key)
  send()
  return true
}

function settleHeld(): void {
  if (gateView(state) !== 'app') {
    // Under the overlay the same person may still come back; after Sign out nothing is theirs to keep.
    if (!sessionExpired(state)) held.clear()
    return
  }
  if (held.size === 0 || !accountKnown()) return
  const saves = [...held]
  held.clear()
  for (const [key, { save, was, kind }] of saves) {
    // Written since by the same person in another tab: that is the newer one.
    const now = readRaw(key)
    if (kind !== 'copy' || now === null || now === was) runHeld(save)
  }
}

function runHeld(save: () => void): void {
  try {
    save()
  } catch {
    // Storage full or blocked: the others must still run.
  }
}

/** Reload at the app root with the last person's browser copies gone, so nothing they had open carries over. */
function startOver(keepFor?: string, keepUnnoted = false): void {
  clearAccountStorage(keepFor, keepUnnoted)
  startingOver = true
  held.clear()
  // Only the hash differs from the root, so navigating there would not reload.
  window.history.replaceState(null, '', '/')
  window.location.reload()
}

/** Before starting over for the person who used this page all along: what they did here goes in under their name. */
function keepOwnSaves(id: string, token: string | null): void {
  const own = [...held.values()].filter((h) => h.kind !== 'copy')
  if (own.length === 0) return
  claimAccountStorage(id, signInMark(token))
  own.forEach((h) => runHeld(h.save))
}

/** Take a /me answer, asked for under the sign-in `token`. Every answer goes through here, so none can put another
 * account on the current page. */
function applyMe(me: AuthMe, token: string | null): void {
  if (startingOver) return
  const expired = sessionExpired(state)
  if (gateView({ status: 'ready', me }) === 'app') {
    const id = identityOf(me)
    const bothKnown = pageOwner !== null && id !== null
    // Once the account may have changed, an unknown side counts as someone else. Before that it only means /me has
    // not answered yet.
    const strict = expired || identityInDoubt || leftUnknown || (gateView(state) === 'app' && token !== signInSeen)
    const otherPerson = strict ? !bothKnown || id !== pageOwner : bothKnown && id !== pageOwner
    if (otherPerson) {
      // A page that has only ever had this one sign-in is still its person's, whatever another tab noted since.
      if (pageOwner === null && id !== null && !leftUnknown && token !== null && token === signInSeen) keepOwnSaves(id, token)
      // Another tab may already have made a store the new person's own.
      startOver(id ?? undefined)
      return
    }
    // The app also shows while /me is unavailable, so it may already have read another person's copies.
    if (gateView(state) === 'app' && pageOwner === null && id !== null &&
      (holdsOthersCopies(id, signInMark(token)) || (ownerRead !== null && ownerRead !== id))) {
      keepOwnSaves(id, token)
      startOver(id, true)
      return
    }
    // Before set(), so no page reads what the last person left.
    if (id !== null) claimAccountStorage(id, signInMark(token))
    pageOwner = id
    identityInDoubt = false
    copiesHidden = false
    signInSeen = token
    if (expired) signIns += 1
  } else if (expired) {
    // Still signed out: keep the overlay (and the drafts under it) rather than swap in Login.
    return
  } else if (state.status === 'ready' && gateView(state) === 'app') {
    // Signed out in another tab: the same as a 401 here.
    markSignedOut(true)
    return
  }
  // Every tab show asks again; the same answer must not re-render the app.
  const same = state.status === 'ready' && !state.expired && JSON.stringify(state.me) === JSON.stringify(me)
  set(same ? state : { status: 'ready', me })
}

let load: Promise<void> | null = null
let retryTimer: ReturnType<typeof setTimeout> | undefined

/** Delays between /me retries while it is unavailable; the last one repeats. */
export const ME_RETRY_MS = [1000, 2000, 5000, 10000, 30000]
// How long /me may fail before a page that cannot tell whose the copies are shows the app. Enough for a blip, so the
// person whose copies they are still opens the page with them.
const WAIT_IN_DOUBT_MS = 2500

function fetchSession(fetchMe: () => Promise<AuthMe>, attempt: number, since = Date.now()): Promise<void> {
  const asked = generation
  const token = readCsrfToken()
  return fetchMe().then(
    (me) => {
      if (asked !== generation) return
      // Someone signed in while the answer was on its way, so it may be about the last person.
      if (readCsrfToken() !== token) return fetchSession(fetchMe, attempt, since)
      applyMe(me, token)
    },
    (e: unknown) => {
      // A 401 already switched to signed out; nothing to retry.
      if (hasStatus(e, 401) || asked !== generation) return
      const doubted = identityInDoubt && gateView(state) === 'app'
      if (state.status !== 'loading' && state.status !== 'unavailable' && !doubted) return
      const others = mayBeOthers(signInMark(token))
      if (state.status === 'loading' && (!others || Date.now() - since >= WAIT_IN_DOUBT_MS)) {
        signInSeen = token
        ownerRead = notedOwner(signInMark(token))
        copiesHidden = others
        set({ status: 'unavailable' })
      }
      const delay = ME_RETRY_MS[Math.min(attempt, ME_RETRY_MS.length - 1)]
      clearTimeout(retryTimer)
      retryTimer = setTimeout(() => void fetchSession(fetchMe, attempt + 1, since), delay)
    },
  )
}

/** Fetch /api/auth/me once per page load (retrying while it fails). */
export function loadSession(fetchMe: () => Promise<AuthMe> = () => apiMe()): Promise<void> {
  load ??= fetchSession(fetchMe, 0)
  return load
}

/** Ask /me again now, e.g. after signing in from another tab. Says what /me answered; 'failed' means it did not. */
export function recheckSession(fetchMe: () => Promise<AuthMe> = () => apiMe()): Promise<'signed_in' | 'signed_out' | 'failed'> {
  const asked = generation
  const token = readCsrfToken()
  return fetchMe().then(
    (me) => {
      if (asked === generation) {
        if (readCsrfToken() !== token) return recheckSession(fetchMe)
        applyMe(me, token)
      }
      return me.auth_enabled && !me.signed_in ? 'signed_out' : 'signed_in'
    },
    () => 'failed' as const,
  )
}

/** Ask /me whether another tab changed who is signed in. The sign-in screens ask by themselves. A failed answer says
 * nothing about the account, so it changes nothing. */
export function noticeOtherTab(fetchMe: () => Promise<AuthMe> = () => apiMe()): Promise<void> {
  if (startingOver || gateView(state) !== 'app') return Promise.resolve()
  return fetchSession(fetchMe, 0)
}

/** Until /me answers, this page may be someone else's. */
function doubt(fetchMe?: () => Promise<AuthMe>): Promise<void> {
  identityInDoubt = true
  generation += 1
  notify()
  return noticeOtherTab(fetchMe)
}

/** Another tab noted `owner` as the one the browser's copies belong to, in place of `previous`. */
export function ownerChanged(owner: string | null, previous: string | null, fetchMe?: () => Promise<AuthMe>): Promise<void> {
  if (startingOver || gateView(state) !== 'app' || owner === pageOwner) return Promise.resolve()
  // This page never learned who it is for, and the copies it read were nobody's. Under the same sign-in the other tab
  // is most likely the same person's, so /me is asked without treating every answer as someone else.
  if (pageOwner === null && previous === null && readCsrfToken() === signInSeen) return noticeOtherTab(fetchMe)
  return doubt(fetchMe)
}

if (typeof window !== 'undefined') {
  window.addEventListener('storage', (e) => {
    // A null key means the whole store was cleared.
    if (e.key === OWNER_KEY || e.key === null) void ownerChanged(e.newValue, e.oldValue)
  })
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') void noticeOtherTab()
  })
}

/** POST /api/auth/logout, then show the Login page. Errors propagate for the caller to show. */
export async function signOut(doLogout: () => Promise<unknown> = () => apiLogout()): Promise<void> {
  try {
    await doLogout()
  } catch (e) {
    // Already signed out on the server: that is the result we wanted.
    if (!(hasStatus(e, 401))) throw e
  }
  // A /me answer from before the sign-out would bring the app back.
  generation += 1
  clearTimeout(retryTimer)
  clearStoredRuns()
  markSignedOut()
}

export function useSession(): SessionState {
  const s = useSyncExternalStore(subscribeSession, getSession, getSession)
  useEffect(() => {
    void loadSession()
  }, [])
  return s
}

export function signInCount(): number {
  return signIns
}

/** Moves when the same person signs back in under the overlay: reads that a 401 stopped depend on it to start again. */
export function useSignInCount(): number {
  return useSyncExternalStore(subscribeSession, signInCount, signInCount)
}

/** accountKnown() for a render. */
export function useAccountKnown(): boolean {
  return useSyncExternalStore(subscribeSession, known, known)
}

/** cancelsAnyJob for the current session. */
export function useCancelsAnyJob(): boolean {
  return cancelsAnyJob(useSession())
}

/** Test-only: forget the session and the cached /me load. */
export function resetSessionForTests(next: SessionState = { status: 'loading' }): void {
  load = null
  clearTimeout(retryTimer)
  state = next
  pageOwner = next.status === 'ready' ? identityOf(next.me) : null
  identityInDoubt = false
  leftUnknown = false
  ownerRead = null
  copiesHidden = false
  signInSeen = readCsrfToken()
  generation += 1
  startingOver = false
  held.clear()
  listeners.clear()
}
