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
 *
 * Any 401 from any call (api/client.ts onUnauthorized) marks the session
 * signed out. App shows the Login page, or, if the app was already on screen,
 * a sign-in overlay above it so unsaved drafts stay mounted. Sign out always
 * shows the Login page, so nothing stays behind on a shared device. A 401 also
 * forgets the stored answers (clearStoredRuns), as Sign out does. The overlay lifts
 * only for the person who was signed in; for anyone else the page starts over.
 */
import { useEffect, useSyncExternalStore } from 'react'

import { logout as apiLogout, me as apiMe, type AuthMe } from '../api/auth'
import type { PcMode } from '../api/pcOnly'
import { onUnauthorized, hasStatus } from '../api/client'
import { claimAccountStorage, clearAccountStorage, clearStoredRuns, holdsOthersCopies } from './useStoredRun'

export type SessionState =
  | { status: 'loading' }
  // expired: signed out by a 401 while the app was on screen, not by Sign out.
  | { status: 'ready'; me: AuthMe; expired?: boolean }
  | { status: 'unavailable' }

type GateView = 'connecting' | 'login' | 'app'

let state: SessionState = { status: 'loading' }
const listeners = new Set<() => void>()

function set(next: SessionState) {
  state = next
  listeners.forEach((l) => l())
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

// The one place the app learns the session is gone: the answers kept in the browser go with it.
onUnauthorized(() => {
  clearStoredRuns()
  markSignedOut(true)
})

// Whose data the page holds (null: not known). Kept through a sign-out, which empties the session's user.
let pageUserId: number | null = null

const userIdOf = (me: AuthMe): number | null => (me.auth_enabled && me.signed_in ? (me.user?.id ?? null) : null)

let startingOver = false

// Pages react to leaving by asking to stay or by parking the open edit again; neither may happen when starting over.
// Listening from load, because browsers may run window listeners for these in the order they were added.
if (typeof window !== 'undefined') {
  for (const type of ['beforeunload', 'pagehide', 'visibilitychange']) {
    window.addEventListener(type, (e) => {
      if (startingOver) e.stopImmediatePropagation()
    }, { capture: true })
  }
}

/** Reload at the app root with the last person's browser copies gone, so nothing they had open carries over. */
function startOver(keepFor?: number): void {
  clearAccountStorage(keepFor)
  startingOver = true
  // Only the hash differs from the root, so navigating there would not reload.
  window.history.replaceState(null, '', '/')
  window.location.reload()
}

/** Take a /me answer. Every answer goes through here, so none can put another account on the current page. */
function applyMe(me: AuthMe): void {
  const expired = sessionExpired(state)
  if (gateView({ status: 'ready', me }) === 'app') {
    const id = userIdOf(me)
    const bothKnown = pageUserId !== null && id !== null
    // Under the overlay an unknown id counts as someone else. Elsewhere it is normal: the PC owner has none.
    const otherPerson = expired ? !bothKnown || id !== pageUserId : bothKnown && id !== pageUserId
    // The app also shows while /me is unavailable, so it may already have read another person's copies.
    const readOthers = gateView(state) === 'app' && pageUserId === null && id !== null && holdsOthersCopies(id)
    if (otherPerson || readOthers) {
      startOver(otherPerson ? undefined : id ?? undefined)
      return
    }
    // Before set(), so no page reads what the last person left.
    if (id !== null) claimAccountStorage(id)
    pageUserId = id
  } else if (expired) {
    // Still signed out: keep the overlay (and the drafts under it) rather than swap in Login.
    return
  }
  set({ status: 'ready', me })
}

let load: Promise<void> | null = null
let retryTimer: ReturnType<typeof setTimeout> | undefined

/** Delays between /me retries while it is unavailable; the last one repeats. */
export const ME_RETRY_MS = [1000, 2000, 5000, 10000, 30000]

function fetchSession(fetchMe: () => Promise<AuthMe>, attempt: number): Promise<void> {
  return fetchMe().then(
    applyMe,
    (e: unknown) => {
      // A 401 already switched to signed out; nothing to retry.
      if (hasStatus(e, 401)) return
      if (state.status !== 'loading' && state.status !== 'unavailable') return
      if (state.status === 'loading') set({ status: 'unavailable' })
      const delay = ME_RETRY_MS[Math.min(attempt, ME_RETRY_MS.length - 1)]
      retryTimer = setTimeout(() => void fetchSession(fetchMe, attempt + 1), delay)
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
  return fetchMe().then(
    (me) => {
      applyMe(me)
      return me.auth_enabled && !me.signed_in ? 'signed_out' : 'signed_in'
    },
    () => 'failed' as const,
  )
}

/** POST /api/auth/logout, then show the Login page. Errors propagate for the caller to show. */
export async function signOut(doLogout: () => Promise<unknown> = () => apiLogout()): Promise<void> {
  try {
    await doLogout()
  } catch (e) {
    // Already signed out on the server: that is the result we wanted.
    if (!(hasStatus(e, 401))) throw e
  }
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

/** cancelsAnyJob for the current session. */
export function useCancelsAnyJob(): boolean {
  return cancelsAnyJob(useSession())
}

/** Test-only: forget the session and the cached /me load. */
export function resetSessionForTests(next: SessionState = { status: 'loading' }): void {
  load = null
  clearTimeout(retryTimer)
  state = next
  pageUserId = next.status === 'ready' ? userIdOf(next.me) : null
  startingOver = false
  listeners.clear()
}
