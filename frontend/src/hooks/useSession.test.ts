import { afterEach, describe, expect, it, vi } from 'vitest'

import type { AuthMe } from '../api/auth'
import { ApiError, getJson } from '../api/client'
import { RUN_KEY_PREFIX, writeStored } from './useStoredRun'
import {
  accountKnown, accountWritesBlocked, noticeOtherTab, ownerChanged, saveWhenAllowed,
  canReadSettings, canSignOut, cancelsAnyJob, gateView, getSession, isMember, isRemoteAdmin, pickedForYou, loadSession, markSignedOut, ME_RETRY_MS, menuUser, recheckSession,
  resetSessionForTests, sessionExpired, signInCount, signOut, subscribeSession,
  type SessionState,
} from './useSession'

const user = { id: 1, email: 'alex@example.com', display_name: 'Alex', is_admin: true, is_local_owner: false }
const meOf = (over: Partial<AuthMe> = {}): AuthMe => ({
  auth_enabled: true, signed_in: true, sign_in_configured: true, zone: 'internet', user, permissions: ['lines.edit'], ...over,
})
const ready = (over: Partial<AuthMe> = {}): SessionState => ({ status: 'ready', me: meOf(over) })

afterEach(() => resetSessionForTests())

describe('gate', () => {
  it('loading shows Connecting', () => {
    expect(gateView({ status: 'loading' })).toBe('connecting')
  })
  it('auth on + signed out shows only Login', () => {
    expect(gateView(ready({ signed_in: false, user: null }))).toBe('login')
    expect(gateView(ready({ signed_in: false, user: null, sign_in_configured: false }))).toBe('login')
  })
  it('auth on + signed in shows the app and the user menu', () => {
    expect(gateView(ready())).toBe('app')
    expect(menuUser(ready())).toEqual(user)
  })
  it('auth off: the app, no menu', () => {
    const off = ready({ auth_enabled: false, signed_in: true, user: { ...user, is_local_owner: true } })
    expect(gateView(off)).toBe('app')
    expect(menuUser(off)).toBeNull()
  })
  it('/me unavailable (API down or restarting): the app, no user, but Sign out stays', () => {
    expect(gateView({ status: 'unavailable' })).toBe('app')
    expect(menuUser({ status: 'unavailable' })).toBeNull()
    expect(canSignOut({ status: 'unavailable' })).toBe(true)
  })
  it('Sign out is offered to a signed-in user, not with auth off or while loading', () => {
    expect(canSignOut(ready())).toBe(true)
    expect(canSignOut(ready({ auth_enabled: false }))).toBe(false)
    expect(canSignOut({ status: 'loading' })).toBe(false)
  })
})

describe('loadSession', () => {
  it('fetches /me once and becomes ready', async () => {
    const m = vi.fn().mockResolvedValue(meOf())
    await Promise.all([loadSession(m), loadSession(m)])
    expect(m).toHaveBeenCalledTimes(1)
    expect(getSession()).toEqual(ready())
  })
  it('a failed /me is unavailable, then retried with capped backoff until it answers', async () => {
    vi.useFakeTimers()
    try {
      const m = vi.fn()
        .mockRejectedValueOnce(new ApiError(502, { code: 'bad_gateway', message: 'x' }))
        .mockRejectedValueOnce(new ApiError(0, { code: 'network_error', message: 'x' }))
        .mockResolvedValue(meOf())
      await loadSession(m)
      expect(getSession()).toEqual({ status: 'unavailable' })
      await vi.advanceTimersByTimeAsync(ME_RETRY_MS[0] - 1)
      expect(m).toHaveBeenCalledTimes(1)
      await vi.advanceTimersByTimeAsync(1)
      expect(m).toHaveBeenCalledTimes(2)
      expect(getSession()).toEqual({ status: 'unavailable' })
      await vi.advanceTimersByTimeAsync(ME_RETRY_MS[1])
      expect(m).toHaveBeenCalledTimes(3)
      expect(getSession()).toEqual(ready())
      await vi.advanceTimersByTimeAsync(60_000)
      expect(m).toHaveBeenCalledTimes(3)
    } finally {
      vi.useRealTimers()
    }
  })
  it('the retry delay stops growing at the cap', async () => {
    vi.useFakeTimers()
    try {
      const m = vi.fn().mockRejectedValue(new ApiError(502, { code: 'bad_gateway', message: 'x' }))
      await loadSession(m)
      const total = ME_RETRY_MS.reduce((a, b) => a + b, 0)
      await vi.advanceTimersByTimeAsync(total)
      const n = m.mock.calls.length
      expect(n).toBe(ME_RETRY_MS.length + 1)
      await vi.advanceTimersByTimeAsync(ME_RETRY_MS[ME_RETRY_MS.length - 1])
      expect(m).toHaveBeenCalledTimes(n + 1)
    } finally {
      vi.useRealTimers()
    }
  })
  it('a 401 from /me is not retried', async () => {
    vi.useFakeTimers()
    try {
      markSignedOut()
      const m = vi.fn().mockRejectedValue(new ApiError(401, { code: 'unauthorized', message: 'x' }))
      await loadSession(m)
      await vi.advanceTimersByTimeAsync(60_000)
      expect(m).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })
  it('recheckSession asks /me again and applies the answer', async () => {
    resetSessionForTests(ready({ signed_in: false, user: null }))
    await recheckSession(() => Promise.resolve(meOf()))
    expect(getSession()).toEqual(ready())
  })
  it('recheckSession tells a signed-out answer from a failed request', async () => {
    resetSessionForTests(ready({ signed_in: false, user: null }))
    expect(await recheckSession(() => Promise.resolve(meOf({ signed_in: false, user: null })))).toBe('signed_out')
    expect(await recheckSession(() => Promise.reject(new Error('offline')))).toBe('failed')
    expect(await recheckSession(() => Promise.resolve(meOf()))).toBe('signed_in')
  })
})

describe('signed out', () => {
  it('any 401 from the client marks the session signed out', async () => {
    resetSessionForTests(ready())
    const l = vi.fn()
    subscribeSession(l)
    const f = (async () =>
      new Response(JSON.stringify({ error: { code: 'unauthorized', message: 'x' } }), { status: 401 })) as typeof fetch
    await getJson('/api/library/dramas', f).catch(() => null)
    const s = getSession()
    expect(gateView(s)).toBe('login')
    expect(s.status === 'ready' && s.me.user).toBeNull()
    expect(s.status === 'ready' && s.me.permissions).toEqual([])
    expect(l).toHaveBeenCalled()
  })
  it('a 401 keeps the answers stored in the browser, Sign out forgets them', async () => {
    const m = new Map<string, string>()
    const storage = {
      get length() { return m.size },
      key: (i: number) => [...m.keys()][i] ?? null,
      getItem: (k: string) => m.get(k) ?? null,
      setItem: (k: string, v: string) => void m.set(k, v),
      removeItem: (k: string) => void m.delete(k),
    }
    vi.stubGlobal('window', { localStorage: storage })
    writeStored(storage, 'reader.who.1', 'secret answer')
    m.set('theme', 'dark')
    resetSessionForTests(ready())
    const f = (async () =>
      new Response(JSON.stringify({ error: { code: 'unauthorized', message: 'x' } }), { status: 401 })) as typeof fetch
    await getJson('/api/library/dramas', f).catch(() => null)
    const answers = () => [...m.keys()].filter((k) => k.startsWith(RUN_KEY_PREFIX))
    expect(answers()).toEqual([`${RUN_KEY_PREFIX}reader.who.1`])
    await signOut(() => Promise.resolve())
    expect(answers()).toEqual([])
    expect(m.get('theme')).toBe('dark')
    vi.unstubAllGlobals()
  })
  it('a 401 before /me answers still shows Login', async () => {
    markSignedOut()
    expect(gateView(getSession())).toBe('login')
    // The late /me failure does not undo it.
    await loadSession(() => Promise.reject(new ApiError(401, { code: 'unauthorized', message: 'x' })))
    expect(gateView(getSession())).toBe('login')
  })
  it('keeps sign_in_configured from /me', () => {
    resetSessionForTests(ready({ sign_in_configured: false }))
    markSignedOut()
    const s = getSession()
    expect(s.status === 'ready' && s.me.sign_in_configured).toBe(false)
  })
  it('signOut posts logout then shows Login; a 401 counts as signed out', async () => {
    resetSessionForTests(ready())
    const doLogout = vi.fn().mockResolvedValue({})
    await signOut(doLogout)
    expect(doLogout).toHaveBeenCalledTimes(1)
    expect(gateView(getSession())).toBe('login')

    resetSessionForTests(ready())
    await signOut(() => Promise.reject(new ApiError(401, { code: 'unauthorized', message: 'x' })))
    expect(gateView(getSession())).toBe('login')
  })
  it('signOut failure keeps the session and rethrows', async () => {
    resetSessionForTests(ready())
    await expect(
      signOut(() => Promise.reject(new ApiError(0, { code: 'network_error', message: 'down' }))),
    ).rejects.toThrow('down')
    expect(gateView(getSession())).toBe('app')
  })
})

describe('expired mid-visit (sign-in overlay)', () => {
  const signedOutMe = meOf({ signed_in: false, user: null, permissions: [] })
  const unauthorized = (async () =>
    new Response(JSON.stringify({ error: { code: 'unauthorized', message: 'x' } }), { status: 401 })) as typeof fetch

  it('a 401 while the app is on screen is expired, so App keeps the app mounted', async () => {
    resetSessionForTests(ready())
    await getJson('/api/library/dramas', unauthorized).catch(() => null)
    expect(gateView(getSession())).toBe('login')
    expect(sessionExpired(getSession())).toBe(true)
  })
  it('a 401 while /me is unavailable is expired too; one before /me answers is not', async () => {
    resetSessionForTests({ status: 'unavailable' })
    await getJson('/api/x', unauthorized).catch(() => null)
    expect(sessionExpired(getSession())).toBe(true)
    resetSessionForTests()
    await getJson('/api/x', unauthorized).catch(() => null)
    expect(sessionExpired(getSession())).toBe(false)
  })
  it('later 401s do not notify again', async () => {
    resetSessionForTests(ready())
    await getJson('/api/x', unauthorized).catch(() => null)
    const l = vi.fn()
    subscribeSession(l)
    await getJson('/api/x', unauthorized).catch(() => null)
    expect(l).not.toHaveBeenCalled()
  })
  it('Sign out is never expired: the Login page replaces everything', async () => {
    resetSessionForTests(ready())
    await signOut(() => Promise.reject(new ApiError(401, { code: 'unauthorized', message: 'x' })))
    expect(sessionExpired(getSession())).toBe(false)
    resetSessionForTests(ready())
    // The logout POST itself answering 401 goes through the client's 401 hook first.
    await signOut(() => getJson('/api/auth/logout', unauthorized))
    expect(gateView(getSession())).toBe('login')
    expect(sessionExpired(getSession())).toBe(false)
  })
  it('a recheck that is still signed out keeps the overlay; signed in clears it', async () => {
    resetSessionForTests(ready())
    markSignedOut(true)
    await recheckSession(() => Promise.resolve(signedOutMe))
    expect(sessionExpired(getSession())).toBe(true)
    await recheckSession(() => Promise.resolve(meOf()))
    expect(getSession()).toEqual(ready())
  })
  it('the sign-in count moves only when the overlay lifts', async () => {
    resetSessionForTests(ready())
    const before = signInCount()
    await recheckSession(() => Promise.resolve(meOf()))
    markSignedOut(true)
    await recheckSession(() => Promise.resolve(signedOutMe))
    expect(signInCount()).toBe(before)
    await recheckSession(() => Promise.resolve(meOf()))
    expect(signInCount()).toBe(before + 1)
    await recheckSession(() => Promise.resolve(meOf()))
    expect(signInCount()).toBe(before + 1)
  })
})

describe('someone else signs in', () => {
  const fakeStorage = (keys: string[]) => {
    const m = new Map(keys.map((k) => [k, 'x']))
    return {
      m,
      get length() { return m.size },
      key: (i: number) => [...m.keys()][i] ?? null,
      getItem: (k: string) => m.get(k) ?? null,
      setItem: (k: string, v: string) => void m.set(k, v),
      removeItem: (k: string) => void m.delete(k),
    }
  }
  const OWNER = 'baihe.accountOwner'
  const LOCAL_KEPT = ['theme', 'baihe.pref.library.view', 'baihe.pref.browse.phoneSites']
  const SESSION_KEPT = ['baihe.pcProfilePicked', 'baihe.chunkReloadAt']
  const setup = () => {
    const localStorage = fakeStorage([
      'baihe.run.a', 'baihe.draft.1.dub', 'baihe.pref.glossary.ui.1', 'baihe.pref.makeSubtitles.run', 'baihe.pref.live.startedLink',
      'baihe.pref.sources.lastSeries', 'baihe.pref.sources.lastRead.a', 'baihe.pref.sources.moveUndo.1', 'baihe.pref.manga.last.a', 'baihe.pref.review.at.1', 'baihe.pref.watch.at.1', 'baihe.pref.watch.atTime.1', 'baihe.pref.watch.serverSeen.1',
      'baihe.pref.browse.phoneTracked', 'baihe.pref.browse.phoneTrackedGone', 'baihe.pref.browse.phoneReads', 'baihe.pref.browse.phoneSync', ...LOCAL_KEPT,
    ])
    const parked = ['baihe.review.draft.1.2', 'baihe.review.tmDismissed.1', 'baihe.watch.draft.1', 'baihe.characters.mergeUndo.1', 'baihe.characters.renameUndo.1']
    const sessionStorage = fakeStorage([...parked, ...SESSION_KEPT])
    const reload = vi.fn()
    const replaceState = vi.fn()
    vi.stubGlobal('window', { localStorage, sessionStorage, location: { reload }, history: { replaceState } })
    const allLocal = [...localStorage.m.keys()]
    return { reload, replaceState, local: localStorage.m, session: sessionStorage.m, parked, allLocal }
  }
  const other = meOf({ user: { ...user, id: 2, email: 'sam@example.com', display_name: 'Sam' } })
  const noId = meOf({ user: { ...user, id: null } })
  afterEach(() => vi.unstubAllGlobals())

  it('the same person: the overlay lifts, no reload, parked edits kept', async () => {
    const t = setup()
    resetSessionForTests(ready())
    markSignedOut(true)
    expect(await recheckSession(() => Promise.resolve(meOf()))).toBe('signed_in')
    expect(getSession()).toEqual(ready())
    expect(t.reload).not.toHaveBeenCalled()
    expect([...t.session.keys()]).toEqual([...t.parked, ...SESSION_KEPT, OWNER])
  })
  it('a different person: reloads at the root, the overlay stays up, and only the last person’s copies go', async () => {
    const t = setup()
    resetSessionForTests(ready())
    markSignedOut(true)
    await recheckSession(() => Promise.resolve(other))
    expect(t.replaceState).toHaveBeenCalledWith(null, '', '/')
    expect(t.reload).toHaveBeenCalledTimes(1)
    expect(sessionExpired(getSession())).toBe(true)
    expect([...t.local.keys()]).toEqual([...LOCAL_KEPT, OWNER])
    expect([...t.session.keys()]).toEqual([...SESSION_KEPT, OWNER])
  })
  it('an id missing on either side reloads', async () => {
    const t = setup()
    resetSessionForTests({ status: 'unavailable' })
    markSignedOut(true)
    await recheckSession(() => Promise.resolve(meOf()))
    expect(t.reload).toHaveBeenCalledTimes(1)
    resetSessionForTests(ready())
    markSignedOut(true)
    await recheckSession(() => Promise.resolve(noId))
    expect(t.reload).toHaveBeenCalledTimes(2)
    resetSessionForTests({ status: 'ready', me: noId })
    markSignedOut(true)
    await recheckSession(() => Promise.resolve(noId))
    expect(t.reload).toHaveBeenCalledTimes(3)
    expect(sessionExpired(getSession())).toBe(true)
  })
  it('remembers who was signed in from the first /me, and through Sign out', async () => {
    const t = setup()
    await loadSession(() => Promise.resolve(meOf()))
    markSignedOut(true)
    await recheckSession(() => Promise.resolve(meOf()))
    expect(t.reload).not.toHaveBeenCalled()
    await signOut(() => Promise.resolve({}))
    await recheckSession(() => Promise.resolve(other))
    expect(t.reload).toHaveBeenCalledTimes(1)
  })
  it('a first /me that answers late, after the session expired, is held to the same rule', async () => {
    const t = setup()
    resetSessionForTests({ status: 'unavailable' })
    markSignedOut(true)
    await loadSession(() => Promise.resolve(other))
    expect(t.reload).toHaveBeenCalledTimes(1)
    expect(sessionExpired(getSession())).toBe(true)
  })
  it('a fresh page for a different person: the last one’s copies go before anything renders, with no reload', async () => {
    const t = setup()
    t.local.set(OWNER, '1')
    t.session.set(OWNER, '1')
    const seen: string[][] = []
    subscribeSession(() => seen.push([...t.local.keys(), ...t.session.keys()]))
    await loadSession(() => Promise.resolve(other))
    expect(seen.map((keys) => keys.sort())).toEqual([[...LOCAL_KEPT, OWNER, ...SESSION_KEPT, OWNER].sort()])
    expect([t.local.get(OWNER), t.session.get(OWNER)]).toEqual(['2', '2'])
    expect(t.reload).not.toHaveBeenCalled()
  })
  it('a fresh page for the same person, for no noted owner, or for the PC owner keeps everything', async () => {
    for (const [owner, me] of [['1', meOf()], [null, meOf()], ['1', noId]] as const) {
      resetSessionForTests()
      const t = setup()
      if (owner) [t.local, t.session].forEach((m) => m.set(OWNER, owner))
      await loadSession(() => Promise.resolve(me))
      expect([...t.local.keys()]).toEqual([...t.allLocal, OWNER])
      expect([...t.session.keys()]).toEqual([...t.parked, ...SESSION_KEPT, OWNER])
      expect([t.local.get(OWNER), t.session.get(OWNER)]).toEqual(['1', '1'])
    }
  })
  it('this tab’s parked edits go even when another tab already handed the browser to the new person', async () => {
    const t = setup()
    t.local.set(OWNER, '2')
    t.session.set(OWNER, '1')
    await loadSession(() => Promise.resolve(other))
    expect([...t.session.keys()]).toEqual([...SESSION_KEPT, OWNER])
    expect([...t.local.keys()]).toEqual([...t.allLocal, OWNER])
  })
  it('what the old page writes back while it reloads is cleared by the new page', async () => {
    const t = setup()
    resetSessionForTests(ready())
    markSignedOut(true)
    await recheckSession(() => Promise.resolve(other))
    t.local.set('baihe.pref.watch.at.1', 'x')
    resetSessionForTests()
    await loadSession(() => Promise.resolve(other))
    expect([...t.local.keys()]).toEqual([...LOCAL_KEPT, OWNER])
    expect(t.local.get(OWNER)).toBe('2')
  })
  it('an app shown while /me was unavailable reloads when the copies it read were someone else’s', async () => {
    const t = setup()
    t.local.set(OWNER, '1')
    resetSessionForTests({ status: 'unavailable' })
    // This tab's own edits are the new account's, so only the shared store goes.
    t.session.set(OWNER, '2')
    await loadSession(() => Promise.resolve(other))
    expect(t.reload).toHaveBeenCalledTimes(1)
    expect([...t.local.keys()]).toEqual([...LOCAL_KEPT, OWNER])
    expect([...t.session.keys()]).toEqual([...t.parked, ...SESSION_KEPT, OWNER])
  })
  it('the same person’s open page stays when someone else used another tab in between', async () => {
    const t = setup()
    resetSessionForTests(ready())
    markSignedOut(true)
    t.local.set(OWNER, '2')
    await recheckSession(() => Promise.resolve(meOf()))
    expect(t.reload).not.toHaveBeenCalled()
    expect(getSession()).toEqual(ready())
    expect([...t.local.keys()]).toEqual([...LOCAL_KEPT, OWNER])
  })
  it('an account that changed without a 401 reloads too; the PC owner, who has no id, does not', async () => {
    const t = setup()
    resetSessionForTests({ status: 'ready', me: noId })
    await recheckSession(() => Promise.resolve(noId))
    expect(t.reload).not.toHaveBeenCalled()
    resetSessionForTests(ready())
    await recheckSession(() => Promise.resolve(other))
    expect(t.reload).toHaveBeenCalledTimes(1)
  })
})

describe('the account changes outside the overlay', () => {
  const OWNER = 'baihe.accountOwner'
  const PLACE = 'baihe.pref.watch.at.1'
  const DRAFT = 'baihe.review.draft.1.2'
  const store = (init: Record<string, string>) => {
    const m = new Map(Object.entries(init))
    return {
      m,
      get length() { return m.size },
      key: (i: number) => [...m.keys()][i] ?? null,
      getItem: (k: string) => m.get(k) ?? null,
      setItem: (k: string, v: string) => void m.set(k, v),
      removeItem: (k: string) => void m.delete(k),
    }
  }
  /** A browser with a saved place and a parked edit, each store noted as `local`'s and `session`'s (null: nobody's). */
  const setup = (local: string | null, session: string | null = local) => {
    const localStorage = store({ theme: 'dark', [PLACE]: '9', ...(local ? { [OWNER]: local } : {}) })
    const sessionStorage = store({ 'baihe.pcProfilePicked': '1', [DRAFT]: 'x', ...(session ? { [OWNER]: session } : {}) })
    const reload = vi.fn()
    vi.stubGlobal('window', { localStorage, sessionStorage, location: { reload }, history: { replaceState: vi.fn() } })
    return { reload, local: localStorage.m, session: sessionStorage.m }
  }
  const sam = meOf({ user: { ...user, id: 2, email: 'sam@example.com', display_name: 'Sam' } })
  const out = meOf({ signed_in: false, user: null, permissions: [] })
  const pcOwner = meOf({ auth_enabled: false, user: { ...user, id: null, is_local_owner: true } })
  const answers = (me: AuthMe) => vi.fn(() => Promise.resolve(me))
  const down = () => Promise.reject(new ApiError(502, { code: 'bad_gateway', message: 'x' }))
  afterEach(() => vi.unstubAllGlobals())

  it('coming back to a tab whose account changed starts the page over; only device keys stay', async () => {
    const t = setup('1')
    resetSessionForTests(ready())
    await noticeOtherTab(answers(sam))
    expect(t.reload).toHaveBeenCalledTimes(1)
    expect([...t.local.keys()]).toEqual(['theme', OWNER])
    expect([...t.session.keys()]).toEqual(['baihe.pcProfilePicked', OWNER])
    expect(accountKnown()).toBe(false)
    expect(accountWritesBlocked()).toBe(true)
  })
  it('coming back as the same person changes nothing and does not re-render', async () => {
    const t = setup('1')
    resetSessionForTests(ready())
    const before = getSession()
    await noticeOtherTab(answers(meOf()))
    expect(t.reload).not.toHaveBeenCalled()
    expect(getSession()).toBe(before)
    expect(t.session.get(DRAFT)).toBe('x')
  })
  it('signed out in another tab: the overlay, with the page and its parked edits kept', async () => {
    const t = setup('1')
    resetSessionForTests(ready())
    await noticeOtherTab(answers(out))
    expect(sessionExpired(getSession())).toBe(true)
    expect(t.reload).not.toHaveBeenCalled()
    expect(t.session.get(DRAFT)).toBe('x')
  })
  it('a failed answer neither blocks saves nor retries', async () => {
    vi.useFakeTimers()
    try {
      setup('1')
      resetSessionForTests(ready())
      const m = vi.fn(down)
      await noticeOtherTab(m)
      await vi.advanceTimersByTimeAsync(60_000)
      expect(m).toHaveBeenCalledTimes(1)
      expect(accountKnown()).toBe(true)
      expect(accountWritesBlocked()).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })
  it('under the overlay, on Login and before the first answer /me is not asked again', async () => {
    const m = answers(meOf())
    resetSessionForTests(ready())
    markSignedOut(true)
    await noticeOtherTab(m)
    await ownerChanged('2', '1', m)
    resetSessionForTests({ status: 'ready', me: out })
    await noticeOtherTab(m)
    resetSessionForTests()
    await ownerChanged('2', '1', m)
    expect(m).not.toHaveBeenCalled()
  })
  it('new copies by someone else hold saves until /me answers; the same person then goes on', async () => {
    const t = setup('2', '1')
    resetSessionForTests(ready())
    let answer!: (me: AuthMe) => void
    const asked = ownerChanged('2', '1', () => new Promise<AuthMe>((r) => (answer = r)))
    expect(accountKnown()).toBe(false)
    expect(accountWritesBlocked()).toBe(true)
    answer(meOf())
    await asked
    expect(accountKnown()).toBe(true)
    expect(accountWritesBlocked()).toBe(false)
    expect(t.reload).not.toHaveBeenCalled()
    expect(t.session.get(DRAFT)).toBe('x')
    expect([t.local.get(OWNER), t.local.has(PLACE)]).toEqual(['1', false])
  })
  it('new copies by someone else who is signed in now: starts over and keeps what is already theirs', async () => {
    const t = setup('2', '1')
    resetSessionForTests(ready())
    await ownerChanged('2', '1', answers(sam))
    expect(t.reload).toHaveBeenCalledTimes(1)
    expect([t.local.get(OWNER), t.local.get(PLACE)]).toEqual(['2', '9'])
    expect(t.session.has(DRAFT)).toBe(false)
  })
  it('its own owner noted again asks nothing', async () => {
    const m = answers(meOf())
    resetSessionForTests(ready())
    await ownerChanged('1', '2', m)
    expect(m).not.toHaveBeenCalled()
    expect(accountKnown()).toBe(true)
  })
  it('while it is in doubt, a failed /me is asked again until it answers', async () => {
    vi.useFakeTimers()
    try {
      setup('2', '1')
      resetSessionForTests(ready())
      const m = vi.fn(answers(meOf())).mockImplementationOnce(down)
      await ownerChanged('2', '1', m)
      expect(accountWritesBlocked()).toBe(true)
      await vi.advanceTimersByTimeAsync(ME_RETRY_MS[0])
      expect(accountKnown()).toBe(true)
      await vi.advanceTimersByTimeAsync(60_000)
      expect(m).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })
  it('an answer asked for before the copies changed hands does not settle the doubt', async () => {
    setup('2', '1')
    resetSessionForTests(ready())
    let early!: (me: AuthMe) => void
    const first = noticeOtherTab(() => new Promise<AuthMe>((r) => (early = r)))
    const second = ownerChanged('2', '1', () => new Promise<AuthMe>(() => {}))
    early(meOf())
    await first
    expect(accountKnown()).toBe(false)
    void second
  })
  it('an answer asked for before Sign out does not bring the app back', async () => {
    setup('1')
    resetSessionForTests(ready())
    let early!: (me: AuthMe) => void
    const first = noticeOtherTab(() => new Promise<AuthMe>((r) => (early = r)))
    await signOut(() => Promise.resolve({}))
    early(meOf())
    await first
    expect(gateView(getSession())).toBe('login')
  })
  it('Sign out while /me is unavailable: the next account starts over, copies nobody was noted for included', async () => {
    vi.useFakeTimers()
    try {
      const t = setup('2', null)
      // Noted under this same sign-in, so the app shows at once.
      t.local.set('baihe.accountSignIn', 'off')
      const retried = vi.fn(down)
      await loadSession(retried)
      await signOut(() => Promise.resolve({}))
      await vi.advanceTimersByTimeAsync(60_000)
      expect(retried).toHaveBeenCalledTimes(1)
      await recheckSession(answers(out))
      expect(t.reload).not.toHaveBeenCalled()
      await recheckSession(answers(sam))
      expect(t.reload).toHaveBeenCalledTimes(1)
      expect(t.session.has(DRAFT)).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })
  it('an unavailable page that turns out signed out holds the next account to the same rule', async () => {
    const t = setup(null)
    resetSessionForTests({ status: 'unavailable' })
    await recheckSession(answers(out))
    await recheckSession(answers(sam))
    expect(t.reload).toHaveBeenCalledTimes(1)
    expect(t.session.has(DRAFT)).toBe(false)
  })
  it('an unavailable page starts over when the copies changed hands before /me answered', async () => {
    const t = setup('2', null)
    resetSessionForTests({ status: 'unavailable' })
    await ownerChanged('2', '1', answers(sam))
    expect(t.reload).toHaveBeenCalledTimes(1)
    expect(t.session.has(DRAFT)).toBe(false)
  })
  it('after Sign out of an unavailable page, the fresh page that signing in loads clears copies nobody was noted for', async () => {
    const t = setup(null)
    resetSessionForTests({ status: 'unavailable' })
    await signOut(() => Promise.resolve({}))
    resetSessionForTests()
    await loadSession(answers(sam))
    expect([t.local.get(OWNER), t.local.has(PLACE), t.session.has(DRAFT)]).toEqual(['2', false, false])
  })
  it('a save that finds a new sign-in waits for /me, and the same person then goes on', async () => {
    setup('1')
    vi.stubGlobal('document', { cookie: 'baihe_csrf=one' })
    resetSessionForTests(ready())
    expect(accountKnown()).toBe(true)
    vi.stubGlobal('fetch', async () => new Response(JSON.stringify(meOf())))
    vi.stubGlobal('document', { cookie: 'baihe_csrf=two' })
    expect(accountWritesBlocked()).toBe(true)
    expect(accountKnown()).toBe(false)
    await vi.waitFor(() => expect(accountKnown()).toBe(true))
  })
  it('an answer that a new sign-in overtook is asked for again', async () => {
    const t = setup('2')
    vi.stubGlobal('document', { cookie: 'baihe_csrf=one' })
    resetSessionForTests()
    const m = vi.fn(answers(sam)).mockImplementationOnce(async () => {
      vi.stubGlobal('document', { cookie: 'baihe_csrf=two' })
      return meOf()
    })
    await loadSession(m)
    expect(m).toHaveBeenCalledTimes(2)
    expect(menuUser(getSession())?.id).toBe(2)
    expect(t.local.get(PLACE)).toBe('9')
  })
  it('an unavailable page starts over when someone signed in before /me answered', async () => {
    const t = setup('2', null)
    vi.stubGlobal('document', { cookie: 'baihe_csrf=one' })
    resetSessionForTests({ status: 'unavailable' })
    vi.stubGlobal('document', { cookie: 'baihe_csrf=two' })
    await recheckSession(answers(sam))
    expect(t.reload).toHaveBeenCalledTimes(1)
    expect([t.local.get(PLACE), t.session.has(DRAFT)]).toEqual(['9', false])
  })
  it('coming back to an old overlay keeps what the new person already has in this browser', async () => {
    const t = setup('2', '1')
    resetSessionForTests(ready())
    markSignedOut(true)
    await recheckSession(answers(sam))
    expect(t.reload).toHaveBeenCalledTimes(1)
    expect([t.local.get(PLACE), t.session.has(DRAFT)]).toEqual(['9', false])
  })
  it('an unavailable page stays when another tab under the same sign-in first notes the owner', async () => {
    for (const [owner, me] of [['1', meOf()], ['pc', pcOwner]] as const) {
      const t = setup(owner, null)
      resetSessionForTests({ status: 'unavailable' })
      await ownerChanged(owner, null, answers(me))
      expect(t.reload).not.toHaveBeenCalled()
      expect(accountKnown()).toBe(true)
      expect(t.session.get(DRAFT)).toBe('x')
    }
  })
  it('an unavailable page starts over when the owner noted first came with a new sign-in', async () => {
    const t = setup('2', null)
    vi.stubGlobal('document', { cookie: 'baihe_csrf=one' })
    resetSessionForTests({ status: 'unavailable' })
    vi.stubGlobal('document', { cookie: 'baihe_csrf=two' })
    await ownerChanged('2', null, answers(sam))
    expect(t.reload).toHaveBeenCalledTimes(1)
    expect(t.session.has(DRAFT)).toBe(false)
  })
  it('a save put off while in doubt runs once for the same person, the last one per key', async () => {
    setup('2', '1')
    resetSessionForTests(ready())
    const [first, last, elsewhere] = [vi.fn(), vi.fn(), vi.fn()]
    const asked = ownerChanged('2', '1', answers(meOf()))
    saveWhenAllowed('a', first)
    saveWhenAllowed('a', last)
    saveWhenAllowed('b', elsewhere)
    expect(last).not.toHaveBeenCalled()
    await asked
    await noticeOtherTab(answers(meOf()))
    expect([first, last, elsewhere].map((f) => f.mock.calls.length)).toEqual([0, 1, 1])
  })
  it('a save put off under the overlay runs when the same person comes back', async () => {
    setup('1')
    resetSessionForTests(ready())
    markSignedOut(true)
    const save = vi.fn()
    saveWhenAllowed('a', save)
    await recheckSession(answers(out))
    expect(save).not.toHaveBeenCalled()
    await recheckSession(answers(meOf()))
    expect(save).toHaveBeenCalledTimes(1)
  })
  it('a save put off gives way to what the same person saved in another tab since', async () => {
    const t = setup('1')
    resetSessionForTests(ready())
    markSignedOut(true)
    const [stale, fresh] = [vi.fn(), vi.fn()]
    saveWhenAllowed('a', stale)
    saveWhenAllowed('b', fresh)
    t.local.set('a', 'newer')
    await recheckSession(answers(meOf()))
    expect(stale).not.toHaveBeenCalled()
    expect(fresh).toHaveBeenCalledTimes(1)
  })
  it('a save put off is dropped for someone else, and after Sign out', async () => {
    setup('2', '1')
    const save = vi.fn()
    resetSessionForTests(ready())
    const asked = ownerChanged('2', '1', answers(sam))
    saveWhenAllowed('a', save)
    await asked
    resetSessionForTests(ready())
    markSignedOut(true)
    saveWhenAllowed('a', save)
    await signOut(() => Promise.resolve({}))
    await recheckSession(answers(meOf()))
    expect(getSession()).toEqual(ready())
    expect(save).not.toHaveBeenCalled()
  })
  it('an unavailable page keeps this browser’s own saves, but sends nothing', () => {
    resetSessionForTests({ status: 'unavailable' })
    expect(accountKnown()).toBe(false)
    expect(accountWritesBlocked()).toBe(false)
  })
  it('sign-in off: the PC owner keeps their copies, and the first account to sign in later starts clean', async () => {
    const t = setup(null)
    await loadSession(answers(pcOwner))
    expect([t.local.get(OWNER), t.session.get(OWNER), t.local.get(PLACE), t.session.get(DRAFT)]).toEqual(['pc', 'pc', '9', 'x'])
    expect(accountKnown()).toBe(true)
    resetSessionForTests()
    await loadSession(answers(meOf()))
    expect([t.local.get(OWNER), t.local.has(PLACE), t.session.has(DRAFT)]).toEqual(['1', false, false])
    expect(t.reload).not.toHaveBeenCalled()
  })
  it('sign-in off: copies an account left are not shown to the PC owner', async () => {
    const t = setup('2')
    await loadSession(answers(pcOwner))
    expect([t.local.get(OWNER), t.local.has(PLACE), t.session.has(DRAFT)]).toEqual(['pc', false, false])
    expect(t.reload).not.toHaveBeenCalled()
  })
  it('an account’s open page starts over when sign-in is turned off', async () => {
    const t = setup('1')
    resetSessionForTests(ready())
    await noticeOtherTab(answers(pcOwner))
    expect(t.reload).toHaveBeenCalledTimes(1)
    expect(t.session.has(DRAFT)).toBe(false)
  })
})

describe('isRemoteAdmin', () => {
  it('is an admin without admin.library on a signed-in session', () => {
    expect(isRemoteAdmin(ready({ permissions: ['library.read', 'admin.users.read'] }))).toBe(true)
  })
  it('is not the PC admin, a member, the local owner, auth off, or unknown', () => {
    expect(isRemoteAdmin(ready({ permissions: ['library.read', 'admin.library'] }))).toBe(false)
    expect(isRemoteAdmin(ready({ user: { ...user, is_admin: false } }))).toBe(false)
    expect(isRemoteAdmin(ready({ user: { ...user, is_local_owner: true } }))).toBe(false)
    expect(isRemoteAdmin(ready({ auth_enabled: false }))).toBe(false)
    expect(isRemoteAdmin({ status: 'unavailable' })).toBe(false)
    expect(isRemoteAdmin({ status: 'loading' })).toBe(false)
  })
})

describe('isMember', () => {
  it('is a signed-in account that is neither an admin nor the PC owner', () => {
    expect(isMember(ready({ user: { ...user, is_admin: false } }))).toBe(true)
  })
  it('is not an admin, the PC owner, auth off, signed out, or unknown', () => {
    expect(isMember(ready())).toBe(false)
    expect(isMember(ready({ user: { ...user, is_admin: false, is_local_owner: true } }))).toBe(false)
    expect(isMember(ready({ auth_enabled: false, user: { ...user, is_admin: false } }))).toBe(false)
    expect(isMember(ready({ signed_in: false, user: { ...user, is_admin: false } }))).toBe(false)
    expect(isMember({ status: 'unavailable' })).toBe(false)
  })
})

describe('pickedForYou', () => {
  it('picks for a member anywhere and for anyone away from the PC', () => {
    const member = ready({ user: { ...user, is_admin: false } })
    expect(pickedForYou(member, 'local')).toBe('member')
    expect(pickedForYou(member, 'remote')).toBe('member')
    expect(pickedForYou(ready(), 'remote')).toBe('away')
  })
  it('leaves the pickers to an admin at the PC, the PC owner, and auth off', () => {
    expect(pickedForYou(ready(), 'local')).toBeNull()
    expect(pickedForYou(ready(), 'unknown')).toBeNull()
    expect(pickedForYou(ready({ user: { ...user, is_admin: false, is_local_owner: true } }), 'local')).toBeNull()
    expect(pickedForYou(ready({ auth_enabled: false }), 'local')).toBeNull()
    expect(pickedForYou(ready({ auth_enabled: false }), 'remote')).toBeNull()
  })
})

describe('canReadSettings', () => {
  it('is false for a member and for an admin on the household address', () => {
    expect(canReadSettings(ready({ permissions: ['library.read'] }))).toBe(false)
    expect(canReadSettings(ready({ permissions: ['library.read', 'admin.users.read'] }))).toBe(false)
  })
  it('is true with admin.settings, auth off, or a session not known yet', () => {
    expect(canReadSettings(ready({ permissions: ['admin.settings'] }))).toBe(true)
    expect(canReadSettings(ready({ auth_enabled: false }))).toBe(true)
    expect(canReadSettings({ status: 'unavailable' })).toBe(true)
  })
})

describe('cancelsAnyJob', () => {
  it('is an admin anywhere, the local owner, or auth off', () => {
    expect(cancelsAnyJob(ready({ permissions: ['library.read', 'admin.users.read'] }))).toBe(true)
    expect(cancelsAnyJob(ready({ user: { ...user, is_admin: false, is_local_owner: true } }))).toBe(true)
    expect(cancelsAnyJob(ready({ auth_enabled: false }))).toBe(true)
  })
  it('is not a member, or a session not known yet', () => {
    expect(cancelsAnyJob(ready({ user: { ...user, is_admin: false } }))).toBe(false)
    expect(cancelsAnyJob({ status: 'unavailable' })).toBe(false)
    expect(cancelsAnyJob({ status: 'loading' })).toBe(false)
  })
})
