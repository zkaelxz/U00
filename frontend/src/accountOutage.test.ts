import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { AuthMe } from './api/auth'
import { ApiError, getJson, keepaliveFetch } from './api/client'
import { draftFromLine } from './pages/workspace/stages/review/reviewDraft'
import type { EditState } from './pages/workspace/stages/review/LineRow'
import { parkDraft, readParkedDraft } from './pages/workspace/stages/review/useDraftGuard'
import { ACCOUNT_KEYS, browserStorage, writePref } from './hooks/usePersistedState'
import { readDraft, writeDraft } from './hooks/useStageDraft'
import { claimAccountStorage, readStored, removeStored, signInMark, writeStored } from './hooks/useStoredRun'
import {
  accountKnown, accountStorage, copiesInDoubt, gateView, getSession, loadSession, markSignedOut, ME_RETRY_MS, ownerChanged, recheckSession, resetSessionForTests, sendWhenKnown, signOut, writeForAccount,
} from './hooks/useSession'
import { openFix, parkFix, readParkedFix, setParkedAside, takeParked } from './pages/watch/watchLogic'
import { loadGlossaryUi, saveGlossaryUi } from './pages/workspace/stages/glossaryUi'
import { defaultPrefs, markReadTranslated, saveComicPrefs } from './pages/comic/comicLogic'
import { saveChapterPrefs } from './pages/comic/chapterLogic'
import { saveLastRead as saveMangaLastRead } from './pages/manga/mangaLogic'
import { clearedKey } from './pages/workspace/stages/review/compareTranscriptionLogic'
import { loadLastRead, saveLastRead, saveReadList } from './pages/sources/sourceReadLogic'
import { forgetPlace, savePlace, startWatchAt } from './pages/watch/watchPlace'
import { isMarked, loadReads, recordOpen, recordRead, toggleMark } from './phoneReads'
import { changeTracked, noteGone, noteSeen, track, type TrackedPhoneSeries } from './phoneTracked'
import type { ReviewLine } from './types/review'

const store = () => {
  const m = new Map<string, string>()
  return {
    m,
    get length() { return m.size },
    key: (i: number) => [...m.keys()][i] ?? null,
    getItem: (k: string) => m.get(k) ?? null,
    setItem: (k: string, v: string) => void m.set(k, v),
    removeItem: (k: string) => void m.delete(k),
  }
}
const meOf = (id: number, name: string): AuthMe => ({
  auth_enabled: true, signed_in: true, sign_in_configured: true, zone: 'internet', permissions: [],
  user: { id, email: `${name.toLowerCase()}@example.com`, display_name: `${name} Example`, is_admin: false, is_local_owner: false },
})
const alex = meOf(1, 'Alex')
const sam = meOf(2, 'Sam')
const pcOwner: AuthMe = { ...alex, auth_enabled: false, user: { ...alex.user!, id: null, is_local_owner: true } }
const says = (me: AuthMe) => () => Promise.resolve(me)
const down = () => Promise.reject(new ApiError(502, { code: 'bad_gateway', message: 'x' }))

const OWNER = 'baihe.accountOwner'
const PLACE = 'baihe.pref.watch.at.1'
const TIME = 'baihe.pref.watch.atTime.1'
const READS = 'baihe.pref.browse.phoneReads'
const TRACKED = 'baihe.pref.browse.phoneTracked'
const GONE = 'baihe.pref.browse.phoneTrackedGone'

let local: ReturnType<typeof store>
let session: ReturnType<typeof store>
let reload: ReturnType<typeof vi.fn>
let posts: { url: string; body: Record<string, unknown> }[]

/** Signing in sets a new token, which every tab can read. */
const signInAs = (token: string | null) => vi.stubGlobal('document', { cookie: token ? `baihe_csrf=${token}` : '' })
/** How long a page whose copies may be someone else's waits for /me before the app shows. */
const IN_DOUBT = ME_RETRY_MS[0] + ME_RETRY_MS[1]
/** A page load while /me fails, up to where the app shows. */
async function openInOutage() {
  resetSessionForTests()
  forgetPlace(1)
  const now = Date.now()
  await loadSession(down)
  if (getSession().status === 'loading') await vi.advanceTimersByTimeAsync(IN_DOUBT)
  vi.setSystemTime(now)
  expect(getSession().status).toBe('unavailable')
}
/** A page load that /me answers at once. */
async function openAs(me: AuthMe) {
  resetSessionForTests()
  forgetPlace(1)
  await loadSession(says(me))
}

beforeEach(() => {
  vi.useFakeTimers({ now: 1_000_000 })
  local = store()
  session = store()
  reload = vi.fn()
  posts = []
  vi.stubGlobal('window', { localStorage: local, sessionStorage: session, location: { reload }, history: { replaceState: vi.fn() } })
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    posts.push({ url, body: JSON.parse(String(init?.body ?? '{}')) })
    return new Response('{}')
  })
  signInAs('alex-1')
})
afterEach(() => {
  resetSessionForTests()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

const line = { id: 5, idx: 0, start: 1, end: 2, zh: 'zh', en: 'en', speaker: null } as ReviewLine
const typed: EditState = { lineId: 5, base: line, draft: { ...draftFromLine(line), en: 'typed by Alex' }, details: false, note: null }
const fix = { ...openFix(line), draft: 'typed by Alex' }

describe('an edit parked while /me fails', () => {
  const park = () => {
    parkDraft(1, typed)
    parkFix(1, fix, session as unknown as Storage)
  }
  const offered = () => [readParkedDraft(1)?.draft.en, readParkedFix(1, session as unknown as Storage)?.draft]

  it('is dropped for the next account, whoever the tab was noted for', async () => {
    for (const noted of [null, '1', '2']) {
      session.m.clear()
      if (noted) session.m.set(OWNER, noted)
      signInAs('alex-1')
      await openInOutage()
      park()
      signInAs('sam-1')
      await openAs(sam)
      expect(offered()).toEqual([undefined, undefined])
      expect([...session.m.keys()]).toEqual([OWNER])
    }
  })
  it('is offered to the same person after a reload', async () => {
    await openInOutage()
    park()
    await openAs(alex)
    expect(offered()).toEqual(['typed by Alex', 'typed by Alex'])
  })
  it('is offered on the same page once /me answers', async () => {
    await openInOutage()
    park()
    await recheckSession(says(alex))
    expect(offered()).toEqual(['typed by Alex', 'typed by Alex'])
  })
  it('belongs to the PC owner with sign-in off, not to the first account to sign in later', async () => {
    signInAs(null)
    await openInOutage()
    park()
    await openAs(pcOwner)
    expect(offered()).toEqual(['typed by Alex', 'typed by Alex'])
    session.m.delete(OWNER)
    signInAs('sam-1')
    await openAs(sam)
    expect(offered()).toEqual([undefined, undefined])
  })
  it('made on a known account’s page keeps that account through a later sign-in', async () => {
    await openAs(alex)
    park()
    signInAs('alex-2')
    await openInOutage()
    await recheckSession(says(alex))
    expect(offered()).toEqual(['typed by Alex', 'typed by Alex'])
  })
  it('is still theirs when they sign in again before it is offered, one set aside included', async () => {
    await openInOutage()
    park()
    setParkedAside(1, session as unknown as Storage)
    parkFix(1, { ...fix, draft: 'typed later' }, session as unknown as Storage)
    await recheckSession(says(alex))
    markSignedOut(true)
    signInAs('alex-2')
    await recheckSession(says(alex))
    expect(offered()).toEqual(['typed by Alex', 'typed later'])
    takeParked(1, session as unknown as Storage)
    expect(offered()[1]).toBe('typed by Alex')
  })
  it('gives way to the account’s own fix set aside beside it', async () => {
    await openAs(sam)
    parkFix(1, { ...fix, draft: 'typed by Sam' }, session as unknown as Storage)
    await openInOutage()
    setParkedAside(1, session as unknown as Storage)
    parkFix(1, fix, session as unknown as Storage)
    signInAs('sam-1')
    await openAs(sam)
    expect(offered()[1]).toBe('typed by Sam')
  })
  it('never keeps the sign-in token itself', async () => {
    await openInOutage()
    park()
    writeForAccount(PLACE, (s) => s?.setItem(PLACE, '9'))
    expect(JSON.stringify([[...session.m], [...local.m]])).not.toContain('alex-1')
  })
})

const owl: TrackedPhoneSeries = { url: 'https://a.example/s/owl', title: 'Owl Tales', cover: '', site: { name: 'Site A', url: 'https://a.example/list', lang: 'en' }, known: 1, lastRead: '' }
const fox: TrackedPhoneSeries = { ...owl, url: 'https://a.example/s/fox', title: 'Fox Tales' }
const json = (key: string) => JSON.parse(local.m.get(key) ?? 'null')

describe('places and phone lists written while /me fails', () => {
  const write = () => {
    savePlace(1, 42)
    recordRead(owl.url, 'c1')
    recordOpen(owl.url, 'c2')
    changeTracked((l) => track(l, owl))
  }
  it('stay out of a browser noted as another account’s, and never reach that account', async () => {
    signInAs('sam-1')
    await openAs(sam)
    changeTracked((l) => track(l, fox))
    savePlace(1, 7)
    const before = [...local.m]
    signInAs('alex-1')
    await openInOutage()
    write()
    expect([...local.m]).toEqual(before)
    signInAs('sam-2')
    await openAs(sam)
    expect([json(PLACE), json(READS), json(TRACKED).map((t: TrackedPhoneSeries) => t.title)]).toEqual([7, null, ['Fox Tales']])
  })
  it('go in under the account /me names, without anything the other one left', async () => {
    signInAs('sam-1')
    await openAs(sam)
    changeTracked((l) => track(l, fox))
    recordRead(fox.url, 'f1')
    savePlace(1, 7)
    writeDraft(browserStorage(), 1, 'dub', { voice: 'Sam’s' })
    signInAs('alex-1')
    await openInOutage()
    write()
    // A form filled from what was there is not Alex's.
    writeForAccount('baihe.draft.1.dub', (s) => writeDraft(s, 1, 'dub', { voice: 'Sam’s' }))
    await recheckSession(says(alex))
    expect(reload).toHaveBeenCalledTimes(1)
    await openAs(alex)
    expect(local.m.get(OWNER)).toBe('1')
    expect(json(PLACE)).toBe(42)
    expect(json(TRACKED).map((t: TrackedPhoneSeries) => t.title)).toEqual(['Owl Tales'])
    expect(Object.keys(json(READS))).toEqual([owl.url])
    expect(json(READS)[owl.url]).toMatchObject({ read: { c1: 1_000_000 }, last: 'c2' })
    expect(local.m.has('baihe.draft.1.dub')).toBe(false)
  })
  it('go in when another tab of the same sign-in is answered first', async () => {
    local.m.set(OWNER, '2')
    await openInOutage()
    write()
    local.m.set(OWNER, '1')
    await ownerChanged('1', '2', says(alex))
    expect(reload).toHaveBeenCalledTimes(1)
    expect([json(PLACE), json(TRACKED).length]).toEqual([42, 1])
    expect(posts.map((p) => p.body.seconds)).toEqual([42])
  })
  it('show on the page meanwhile', async () => {
    local.m.set(OWNER, '2')
    await openInOutage()
    recordRead(owl.url, 'c1')
    expect(recordOpen(owl.url, 'c2')[owl.url]).toMatchObject({ read: { c1: 1_000_000 }, last: 'c2' })
    toggleMark(owl.url, 'c1')
    expect(isMarked(loadReads()[owl.url], 'c1')).toBe(true)
    savePlace(1, 42)
    expect(accountStorage.getItem(PLACE)).toBe('42')
    expect(local.m.has(READS)).toBe(false)
  })
  it('are kept through a reload for the same sign-in, and join what was there', async () => {
    await openAs(alex)
    changeTracked((l) => track(l, fox))
    await openInOutage()
    write()
    await openInOutage()
    expect(json(PLACE)).toBe(42)
    await openAs(alex)
    expect(json(TRACKED).map((t: TrackedPhoneSeries) => t.title)).toEqual(['Fox Tales', 'Owl Tales'])
    expect(reload).not.toHaveBeenCalled()
  })
  it('in a browser noted as nobody’s belong to that sign-in only', async () => {
    await openInOutage()
    write()
    expect(json(PLACE)).toBe(42)
    signInAs('sam-1')
    await openAs(sam)
    expect([PLACE, READS, TRACKED].filter((k) => local.m.has(k))).toEqual([])

    local.m.clear()
    session.m.clear()
    signInAs('alex-1')
    await openInOutage()
    write()
    await recheckSession(says(alex))
    expect(reload).not.toHaveBeenCalled()
    expect(json(PLACE)).toBe(42)
  })
  it('join the newer list when the same person signed in again', async () => {
    await openAs(alex)
    changeTracked((l) => track(l, fox))
    signInAs('alex-2')
    await openInOutage()
    changeTracked((l) => noteSeen(track(l, owl), owl.url, { known: 4 }))
    noteGone('https://a.example/s/old')
    expect(json(TRACKED)).toHaveLength(1)
    await recheckSession(says(alex))
    expect(json(TRACKED).map((t: TrackedPhoneSeries) => [t.title, t.known])).toEqual([['Fox Tales', 1], ['Owl Tales', 4]])
    expect(json(GONE)).toEqual({ 'https://a.example/s/old': 1_000_000 })
    expect(accountStorage.getItem(TRACKED)).toBe(local.m.get(TRACKED))
  })
  it('are dropped after Sign out', async () => {
    local.m.set(OWNER, '2')
    await openInOutage()
    write()
    await signOut(() => Promise.resolve({}))
    expect(accountStorage.getItem(PLACE)).toBeNull()
    signInAs('sam-1')
    await openAs(sam)
    expect([PLACE, READS, TRACKED].filter((k) => local.m.has(k))).toEqual([])
  })
})

describe('a session that lapses', () => {
  const lapse = () => getJson('/api/library/dramas', async () => new Response('{}', { status: 401 })).catch(() => null)
  const keep = () => {
    writeDraft(browserStorage(), 1, 'transcribe', { extraNames: 'typed by Alex' })
    writeStored(browserStorage(), 'translate.text', 'typed by Alex')
  }
  const kept = () => [...local.m.keys()].filter((k) => /^baihe\.(draft|run)\./.test(k)).length

  it('leaves the typed text for the same person, on the open page and on a fresh one', async () => {
    await openAs(alex)
    keep()
    await lapse()
    signInAs('alex-2')
    await recheckSession(says(alex))
    expect(kept()).toBe(2)
    await lapse()
    signInAs('alex-3')
    await openAs(alex)
    expect(kept()).toBe(2)
  })
  it('leaves it when /me is the one to say so', async () => {
    await openAs(alex)
    keep()
    await recheckSession(says({ ...alex, signed_in: false, user: null }))
    expect(kept()).toBe(2)
  })
  it('hands nothing to the next person to sign in, on the open page or on a fresh one', async () => {
    for (const next of [() => recheckSession(says(sam)), () => openAs(sam)]) {
      signInAs('alex-1')
      await openAs(alex)
      keep()
      await lapse()
      signInAs('sam-1')
      await next()
      expect(kept()).toBe(0)
      local.m.clear()
    }
  })
  it('hands on nothing from a browser that never noted whose it was', async () => {
    keep()
    local.m.delete(OWNER)
    resetSessionForTests()
    await lapse()
    signInAs('sam-1')
    await openAs(sam)
    expect(kept()).toBe(0)
  })

  const isText = (v: unknown): v is string => typeof v === 'string'
  const shown = () => [readDraft(browserStorage(), 1, 'transcribe')?.extraNames ?? null, readStored(browserStorage(), 'translate.text', isText)]
  const out: AuthMe = { ...alex, signed_in: false, user: null }

  it('shows it to nobody whose page /me does not answer for, however the lapse was learnt', async () => {
    for (const end of [lapse, () => recheckSession(says(out)), () => openAs(out)]) {
      // The last sign-in's token can still be read when nobody has signed in since.
      for (const token of ['alex-1', 'sam-1', null]) {
        local.m.clear()
        session.m.clear()
        signInAs('alex-1')
        await openAs(alex)
        keep()
        await end()
        signInAs(token)
        await openInOutage()
        expect(shown()).toEqual([null, null])
        expect(kept()).toBe(2)
      }
    }
  })
  it('keeps a page on Connecting until /me names someone or has failed for a few seconds', async () => {
    const view = () => gateView(getSession())
    for (const [next, seen] of [[alex, ['typed by Alex', 'typed by Alex']], [sam, [null, null]], [null, [null, null]]] as const) {
      local.m.clear()
      session.m.clear()
      signInAs('alex-1')
      await openAs(alex)
      keep()
      await lapse()
      signInAs('next-1')
      resetSessionForTests()
      let answer = down as () => Promise<AuthMe>
      await loadSession(() => answer())
      await vi.advanceTimersByTimeAsync(IN_DOUBT - 1)
      expect(view()).toBe('connecting')
      if (next) answer = says(next)
      await vi.advanceTimersByTimeAsync(1)
      expect(view()).toBe('app')
      expect(shown()).toEqual(seen)
      expect(reload).not.toHaveBeenCalled()
    }
  })
  it('does not ask again before showing the app when /me took long to fail', async () => {
    await openAs(alex)
    keep()
    await lapse()
    resetSessionForTests()
    const hangs = () => new Promise<AuthMe>((_, reject) => setTimeout(() => reject(new Error('timed out')), 120_000))
    void loadSession(hangs)
    await vi.advanceTimersByTimeAsync(119_999)
    expect(getSession().status).toBe('loading')
    await vi.advanceTimersByTimeAsync(1)
    expect(getSession().status).toBe('unavailable')
    expect(shown()).toEqual([null, null])
  })
  it('gives it back once /me names the same person, whatever a page that could not show it saved meanwhile', async () => {
    for (const otherTabFirst of [false, true]) {
      signInAs('alex-1')
      await openAs(alex)
      keep()
      await lapse()
      signInAs('alex-2')
      await openInOutage()
      if (otherTabFirst) claimAccountStorage('1', signInMark('alex-2'))
      // A form that opens without its draft stores its defaults, and a text box without its text forgets the copy.
      writeForAccount('baihe.draft.1.transcribe', (s) => writeDraft(s, 1, 'transcribe', { extraNames: '' }))
      writeForAccount('baihe.run.translate.text', (s) => removeStored(s, 'translate.text'))
      writeForAccount('baihe.run.reader.ask', (s) => writeStored(s, 'reader.ask', 'typed in the outage'))
      await recheckSession(says(alex))
      expect(reload).not.toHaveBeenCalled()
      expect(shown()).toEqual(['typed by Alex', 'typed by Alex'])
      expect(readStored(browserStorage(), 'reader.ask', isText)).toBe('typed in the outage')
      local.m.clear()
    }
  })
  it('leaves a page its own copies when another tab hears of the lapse first', async () => {
    await openAs(alex)
    keep()
    await openInOutage()
    // The other tab's note that the sign-in is over.
    local.m.delete('baihe.accountSignIn')
    expect(shown()).toEqual(['typed by Alex', 'typed by Alex'])
    writeForAccount('baihe.run.translate.text', (s) => writeStored(s, 'translate.text', 'typed since'))
    await recheckSession(says(alex))
    expect(shown()).toEqual(['typed by Alex', 'typed since'])
  })
})

describe('a page left before /me named anyone', () => {
  it('writes nothing more after Sign out, or when /me says signed out', async () => {
    const out: AuthMe = { ...alex, signed_in: false, user: null }
    for (const leave of [() => signOut(() => Promise.resolve({})), () => recheckSession(says(out))]) {
      local.m.clear()
      local.m.set(OWNER, '2')
      local.m.set(PLACE, '7')
      signInAs('alex-1')
      await openInOutage()
      const before = [...local.m]
      await leave()
      savePlace(1, 42)
      recordRead(owl.url, 'c1')
      expect([...local.m]).toEqual(before)
    }
  })
  it('starts over when it read another account’s copies, though another tab has cleared them since', async () => {
    for (const [i, note] of [OWNER, 'baihe.accountSignIn'].entries()) {
      local.m.clear()
      session.m.clear()
      local.m.set(note, '2')
      await openInOutage()
      writeForAccount('baihe.draft.1.dub', (s) => writeDraft(s, 1, 'dub', { voice: 'Sam’s' }))
      local.m.delete(note)
      local.m.set(OWNER, '1')
      await recheckSession(says(alex))
      expect(reload).toHaveBeenCalledTimes(i + 1)
      expect(local.m.has('baihe.draft.1.dub')).toBe(false)
    }
  })
  it('tells its own copies from those that may be someone else’s', async () => {
    await openAs(alex)
    expect(copiesInDoubt()).toBe(false)
    await openInOutage()
    expect(copiesInDoubt()).toBe(false)
    signInAs('sam-1')
    await openInOutage()
    expect(copiesInDoubt()).toBe(true)
  })
})

describe('progress put off during the account check', () => {
  it('a watch place is kept and sent once the same person is confirmed, as of when it was reached', async () => {
    await openAs(alex)
    const asked = ownerChanged('2', '1', says(alex))
    expect(savePlace(1, 30)).toBe(false)
    vi.setSystemTime(1_005_000)
    savePlace(1, 35)
    vi.setSystemTime(1_009_000)
    expect(posts).toEqual([])
    expect(local.m.has(PLACE)).toBe(false)
    await asked
    expect([json(PLACE), json(TIME)]).toEqual([35, 1_005_000])
    expect(posts).toHaveLength(1)
    expect(posts[0]).toMatchObject({ url: '/api/reader/dramas/1/watch-position', body: { seconds: 35, at_ms: 1_005_000 } })
  })
  it('a watch place reached while /me fails is sent when it answers', async () => {
    await openInOutage()
    savePlace(1, 30)
    expect(posts).toEqual([])
    await recheckSession(says(alex))
    expect(posts.map((p) => p.body.seconds)).toEqual([30])
  })
  it('a save put off outlives the page starting over', async () => {
    const send = vi.fn()
    await openInOutage()
    sendWhenKnown('a', send)
    await recheckSession(says(alex))
    expect(send).toHaveBeenCalledWith(keepaliveFetch)
    sendWhenKnown('a', send)
    expect(send).toHaveBeenLastCalledWith()
  })
  it('a place another tab moved on from since is neither kept nor sent', async () => {
    await openAs(alex)
    markSignedOut(true)
    savePlace(1, 30)
    local.m.set(PLACE, '90')
    local.m.set(TIME, '1000500')
    await recheckSession(says(alex))
    expect(json(PLACE)).toBe(90)
    expect(posts).toEqual([])
  })
  it('is dropped for another account', async () => {
    await openAs(alex)
    const send = vi.fn()
    markSignedOut(true)
    savePlace(1, 30)
    sendWhenKnown('reader.progress.1', send)
    signInAs('sam-1')
    await recheckSession(says(sam))
    expect(reload).toHaveBeenCalledTimes(1)
    await openAs(sam)
    expect(send).not.toHaveBeenCalled()
    expect(posts).toEqual([])
    expect(local.m.has(PLACE)).toBe(false)
  })
  it('only the last one per title is sent, and a save made since replaces it', async () => {
    await openAs(alex)
    markSignedOut(true)
    const [first, last, other] = [vi.fn(), vi.fn(), vi.fn()]
    sendWhenKnown('a', first)
    sendWhenKnown('a', last)
    sendWhenKnown('b', other)
    await recheckSession(says(alex))
    expect([first, last, other].map((f) => f.mock.calls.length)).toEqual([0, 1, 1])
    expect(accountKnown()).toBe(true)
    sendWhenKnown('a', first)
    expect(first).toHaveBeenCalledTimes(1)
  })
  it('a start picked from the topic list waits too', async () => {
    local.m.set(OWNER, '2')
    await openInOutage()
    startWatchAt(1, 60)
    expect(local.m.has(PLACE)).toBe(false)
    await recheckSession(says(alex))
    expect([json(PLACE), json(TIME)]).toEqual([60, 1_000_000])
  })
})

describe('browserStorage', () => {
  const every = ACCOUNT_KEYS.map((k) => `${k}x`)
  const writeAll = () => every.forEach((k) => browserStorage()!.setItem(k, '"mine"'))

  it('holds every key that belongs to the account until it is known whose it is, and reads it back meanwhile', async () => {
    local.m.set(OWNER, '2')
    await openInOutage()
    writeAll()
    expect([...local.m.keys()]).toEqual([OWNER])
    expect(every.map((k) => browserStorage()!.getItem(k))).toEqual(every.map(() => '"mine"'))
    signInAs('sam-1')
    await openAs(sam)
    expect(every.filter((k) => local.m.has(k))).toEqual([])
  })
  it('writes them once the same person is confirmed, and none for anyone else', async () => {
    for (const [who, kept] of [[alex, every], [sam, []]] as const) {
      local.m.clear()
      signInAs('alex-1')
      await openAs(alex)
      markSignedOut(true)
      writeAll()
      expect(every.filter((k) => local.m.has(k))).toEqual([])
      await recheckSession(says(who))
      expect(every.filter((k) => local.m.has(k))).toEqual(kept)
    }
  })
  it('covers the helpers that write through it', async () => {
    await openAs(alex)
    markSignedOut(true)
    const before = [...local.m]
    saveGlossaryUi(1, { english: { 3: 'typed' } })
    saveLastRead(browserStorage(), 'site', 'owl', { chapter: 'c', page: 2 })
    writeStored(browserStorage(), 'glossary.1', { run: 'r', value: 1 })
    writeDraft(browserStorage(), 1, 'dub', { voice: 'a' })
    saveReadList(browserStorage(), 'site', 'owl', [{ id: 'c', title: 'One' }])
    saveMangaLastRead(browserStorage(), 'site', 'owl', { chapter: 'c', page: 2 } as never)
    saveComicPrefs(browserStorage(), 1, defaultPrefs('manga', null))
    saveChapterPrefs(browserStorage(), 1, { chapterOnly: true, showHidden: false })
    markReadTranslated(browserStorage(), 1, 'job')
    writePref(browserStorage(), clearedKey(1), 5)
    writePref(browserStorage(), 'comic.englishAsIRead.1', 'on')
    writePref(browserStorage(), 'sources.importInto.site:owl', 1)
    writePref(browserStorage(), 'source.optionsSaved.1', true)
    writePref(browserStorage(), 'manga.view.site/owl', {})
    writePref(browserStorage(), 'jobs.filters', {})
    expect([...local.m]).toEqual(before)
    expect(loadLastRead(browserStorage(), 'site', 'owl')).toEqual({ chapter: 'c', page: 2 })
    await recheckSession(says(alex))
    // Beside the 16: whose the copies are, and under which sign-in.
    expect(local.m.size).toBe(2 + 16)
  })
  it('does not build on what another tab left for someone else', async () => {
    await openAs(alex)
    const asked = ownerChanged('2', '1', says(alex))
    local.m.set(OWNER, '2')
    local.m.set('baihe.pref.sources.lastRead.site/owl', JSON.stringify({ chapter: 'sam', page: 1 }))
    expect(loadLastRead(browserStorage(), 'site', 'owl')).toBeNull()
    local.m.set('baihe.pref.glossary.ui.1', JSON.stringify({ v: 1, english: { 3: 'by Sam' } }))
    saveGlossaryUi(1, { english: { 4: 'by Alex' } })
    await asked
    expect(loadGlossaryUi(1).english).toEqual({ 4: 'by Alex' })
    expect(local.m.has('baihe.pref.sources.lastRead.site/owl')).toBe(false)
  })
  it('writes what describes the browser straight away', async () => {
    local.m.set(OWNER, '2')
    await openInOutage()
    expect(writePref(browserStorage(), 'library.view', 'list')).toBe(true)
    expect(json('baihe.pref.library.view')).toBe('list')
  })
  it('says so when the browser is full, and one save that fails does not stop the others', async () => {
    await openAs(alex)
    const setItem = local.setItem
    local.setItem = (k, v) => { if (k.includes('glossary')) throw new Error('full'); setItem(k, v) }
    expect(writePref(browserStorage(), 'glossary.ui.1', {})).toBe(false)
    markSignedOut(true)
    writePref(browserStorage(), 'glossary.ui.1', {})
    writePref(browserStorage(), 'manga.last.a', {})
    await recheckSession(says(alex))
    expect(local.m.has('baihe.pref.manga.last.a')).toBe(true)
  })
})
