import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { getSession, markSignedOut, resetSessionForTests, type SessionState } from './hooks/useSession'
import { movePhoneSeries, movedFrom, undoPhoneMove } from './phoneMigrate'
import { applyRows, buildRows, locate, syncPhone } from './phoneSync'
import type { TrackedPhoneSeries } from './phoneTracked'
import { historyRows, isMarked, isRead, loadReads, readCount, recordOpen, recordRead, setRead, toggleMark, type PhoneReads } from './phoneReads'

const SITES = [{ id: 4, name: 'Site A', url: 'https://a.example/list', popular_url: 'https://a.example/list', latest_url: '', lang: 'en' }]
const SITE = { name: 'Site A', url: 'https://a.example/list', lang: 'en' }
const owl: TrackedPhoneSeries = { url: 'https://a.example/s/owl', title: 'Owl Tales', cover: 'https://a.example/c.jpg', site: SITE, known: 12, lastRead: 'https://a.example/s/owl/3', at: 100 }

describe('locate', () => {
  it('finds the saved site by origin and keeps only the path', () => {
    expect(locate('https://a.example/s/owl?x=1', SITES)).toEqual({ site: SITES[0], path: '/s/owl?x=1' })
    expect(locate('https://other.example/s/owl', SITES)).toBeNull()
    expect(locate('not a url', SITES)).toBeNull()
  })
})

describe('buildRows', () => {
  it('sends changed series without full addresses or covers, and removals as tombstones', () => {
    const reads: PhoneReads = { [owl.url]: { read: { 'https://a.example/s/owl/1': 5 }, last: 'https://a.example/s/owl/1', lastAt: 5, at: 200, marked: { 'https://a.example/s/owl/2': true } } }
    const gone = { 'https://a.example/s/fox': 300 }
    const rows = buildRows([owl], gone, reads, SITES, 0)
    expect(rows.map((r) => [r.key, r.kind, r.deleted])).toEqual([
      ['t:4:/s/owl', 'tracked', false], ['r:4:/s/owl', 'reads', false], ['t:4:/s/fox', 'tracked', true]])
    const all = rows.map((r) => r.payload).join('')
    expect(all).not.toContain('a.example')
    expect(all).not.toContain('c.jpg')
    expect(JSON.parse(rows[1].payload).read).toEqual({ '/s/owl/1': 5 })
  })

  it('skips what was already sent and series from a site that is not saved', () => {
    const other = { ...owl, url: 'https://zzz.example/s/x' }
    expect(buildRows([owl, other], {}, {}, SITES, 100)).toEqual([])
    expect(buildRows([other], {}, {}, SITES, 0)).toEqual([])
  })

  it('sends every mark of a long series, and the newest ones of a list over the size limit', () => {
    const sent = (length: number) => {
      const read = Object.fromEntries(Array.from({ length }, (_, i) => [`https://a.example/s/owl/${i}`, i + 1]))
      return buildRows([], {}, { [owl.url]: { read, last: '', lastAt: 1, at: 5 } }, SITES, 0)[0].payload
    }
    expect(Object.keys(JSON.parse(sent(3000)).read)).toHaveLength(3000)
    expect(new TextEncoder().encode(sent(20_000)).length).toBeLessThanOrEqual(250_000)
    expect(JSON.parse(sent(20_000)).read).toHaveProperty('/s/owl/19999')
  })
})

describe('buildRows limits', () => {
  it('keeps back a path the PC would refuse, and a long list of CJK-titled marks stays under the byte limit', () => {
    const spaced = { ...owl, url: 'https://a.example/s/has space' }
    expect(buildRows([spaced], {}, {}, SITES, 0)).toEqual([])
    const long = { ...owl, url: `https://a.example/${'a'.repeat(600)}` }
    expect(buildRows([long], {}, {}, SITES, 0)).toEqual([])
    const read = Object.fromEntries(Array.from({ length: 20_000 }, (_, i) => [`https://a.example/s/owl/${i}`, i + 1]))
    const [row] = buildRows([], {}, { [owl.url]: { read, last: '', lastAt: 1, at: 5, info: { title: '日本語'.repeat(50), cover: '', site: SITE, chapter: '' } } }, SITES, 0)
    expect(new TextEncoder().encode(row.payload).length).toBeLessThanOrEqual(250_000)
  })
})

describe('applyRows', () => {
  const stored = (key: string, kind: 'tracked' | 'reads', payload: object, updated_ms: number, deleted = false) => ({ key, kind, payload: JSON.stringify(payload), updated_ms, deleted, seq: 1 })

  it('restores a followed series and its marks on a fresh phone', () => {
    const out = applyRows([
      stored('t:4:/s/owl', 'tracked', { title: 'Owl Tales', known: 12, lastRead: '/s/owl/3' }, 100),
      stored('r:4:/s/owl', 'reads', { read: { '/s/owl/1': 5 }, marked: { '/s/owl/2': true }, last: '/s/owl/1', lastAt: 5, title: 'Owl Tales', chapter: '/s/owl/1' }, 200),
    ], [], {}, {}, SITES)
    expect(out.tracked[0]).toMatchObject({ url: owl.url, title: 'Owl Tales', known: 12, lastRead: 'https://a.example/s/owl/3', cover: '' })
    // A bookmark sent as `true` has no known time.
    expect(out.reads[owl.url]).toMatchObject({ read: { 'https://a.example/s/owl/1': 5 }, marked: { 'https://a.example/s/owl/2': 1 } })
    expect(out.reads[owl.url].info?.site).toEqual({ ...SITE, popular_url: SITE.url, latest_url: '' })
  })

  it('keeps the phone\'s own copy when it is newer, and removes a series another phone stopped', () => {
    const newer = applyRows([stored('t:4:/s/owl', 'tracked', { title: 'Old', known: 1 }, 50)], [owl], {}, {}, SITES)
    expect(newer.tracked[0].title).toBe('Owl Tales')
    const removed = applyRows([stored('t:4:/s/owl', 'tracked', {}, 500, true)], [owl], {}, {}, SITES)
    expect(removed.tracked).toEqual([])
    expect(removed.gone[owl.url]).toBe(500)
  })

  it('does not bring back a series stopped on this phone after the PC\'s copy', () => {
    const out = applyRows([stored('t:4:/s/owl', 'tracked', { title: 'Owl Tales' }, 100)], [], { [owl.url]: 400 }, {}, SITES)
    expect(out.tracked).toEqual([])
  })

  it('ignores rows for sites this phone does not list', () => {
    const out = applyRows([stored('t:9:/s/owl', 'tracked', { title: 'Owl Tales' }, 100)], [], {}, {}, SITES)
    expect(out.tracked).toEqual([])
  })
})

describe('a series moved to another site', () => {
  const both = [...SITES, { id: 7, name: 'Site B', url: 'https://b.example/top', popular_url: '', latest_url: '', lang: 'en' }]
  const there = 'https://b.example/t/owl'
  const moved: PhoneReads = { [owl.url]: { read: { 'https://a.example/s/owl/1': 5 }, last: '', lastAt: 0, at: 200, movedTo: there, known: 12 } }
  // What the PC answers another phone with.
  const relayed = (rows: ReturnType<typeof buildRows>) => rows.map((r, i) => ({ ...r, seq: i + 1 }))

  it('goes to the other phones as a site id and a path, and comes back as the address', () => {
    const rows = buildRows([], {}, moved, both, 0)
    expect(JSON.parse(rows[0].payload)).toMatchObject({ movedTo: '7:/t/owl', known: 12 })
    expect(rows[0].payload).not.toContain('b.example')
    expect(applyRows(relayed(rows), [], {}, {}, both).reads[owl.url]).toMatchObject({ movedTo: there, known: 12 })
  })

  it('reads and sends what has no such mark as before', () => {
    const rows = buildRows([], {}, { [owl.url]: { ...moved[owl.url], movedTo: undefined } }, both, 0)
    expect(JSON.parse(rows[0].payload)).toEqual({ read: { '/s/owl/1': 5 }, marked: {}, last: '', lastAt: 0, title: '', chapter: '' })
    expect(applyRows(relayed(rows), [], {}, {}, both).reads[owl.url]).not.toHaveProperty('movedTo')
  })

  it('is not marked where the new site is not listed, on either side', () => {
    expect(JSON.parse(buildRows([], {}, moved, SITES, 0)[0].payload)).not.toHaveProperty('movedTo')
    expect(applyRows(relayed(buildRows([], {}, moved, both, 0)), [], {}, {}, SITES).reads[owl.url]).not.toHaveProperty('movedTo')
  })

  it('can be undone on another phone, also for a series that was never opened', () => {
    const { reads } = applyRows(relayed(buildRows([], {}, { [owl.url]: { ...moved[owl.url], info: { title: 'Owl Tales', cover: '', site: SITE, chapter: '' } } }, both, 0)), [], {}, {}, both)
    expect(movedFrom(reads, there, 300)).toEqual({ url: owl.url, title: 'Owl Tales', site: 'Site A', at: 200 })
  })

  it('takes the series over on another phone that had it, and an undo gives it back', () => {
    const m = new Map([['baihe.pref.browse.phoneTracked', JSON.stringify([owl])]])
    vi.stubGlobal('window', { localStorage: { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v) } })
    const history = (reads: PhoneReads) => historyRows(reads).map((r) => r.url)
    recordOpen(owl.url, 'https://a.example/s/owl/3', 150, { title: owl.title, cover: '', site: SITE, chapter: 'https://a.example/s/owl/3' })
    const stored = <T,>(key: string): T => JSON.parse(m.get(`baihe.pref.browse.${key}`)!) as T
    const rowsSince = (since: number) => relayed(buildRows(stored('phoneTracked'), stored('phoneTrackedGone'), loadReads(), both, since))
    let other = { tracked: [owl], gone: {}, reads: loadReads() }

    const pairs = new Map([['https://a.example/s/owl/3', `${there}/3`]])
    movePhoneSeries(owl, { url: there, title: owl.title, cover: '', site: { name: 'Site B', url: 'https://b.example/top', lang: 'en' }, known: 12 }, { pairs }, 1000)
    other = applyRows(rowsSince(500), other.tracked, other.gone, other.reads, both)
    expect(other.tracked.map((t) => t.url)).toEqual([there])
    expect(history(other.reads)).toEqual([there])

    undoPhoneMove(owl.url, there, 2000)
    other = applyRows(rowsSince(1500), other.tracked, other.gone, other.reads, both)
    expect(other.tracked).toMatchObject([{ url: owl.url, title: 'Owl Tales', known: 12 }])
    expect(history(other.reads)).toEqual([owl.url])
    vi.unstubAllGlobals()
  })

  it('is listed once after an undo, also when the chapter last read was not found on the new site', () => {
    const m = new Map([['baihe.pref.browse.phoneTracked', JSON.stringify([owl])]])
    vi.stubGlobal('window', { localStorage: { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v) } })
    recordOpen(owl.url, 'https://a.example/s/owl/3', 150, { title: owl.title, cover: '', site: SITE, chapter: 'https://a.example/s/owl/3' })
    let pc: PhoneReads = {}
    const synced = () => { pc = applyRows(relayed(buildRows([], {}, loadReads(), both, 0)), [], {}, pc, both).reads }
    movePhoneSeries(owl, { url: there, title: owl.title, cover: '', site: { name: 'Site B', url: 'https://b.example/top', lang: 'en' }, known: 12 }, { pairs: new Map() }, 1000)
    synced()
    undoPhoneMove(owl.url, there, 2000)
    synced()
    const back = applyRows(relayed(buildRows([], {}, pc, both, 0)), [], {}, loadReads(), both).reads
    expect(historyRows(back).map((r) => r.url)).toEqual([owl.url])
    vi.unstubAllGlobals()
  })
})

const signedIn: SessionState = {
  status: 'ready',
  me: { auth_enabled: true, signed_in: true, sign_in_configured: true, zone: 'internet', user: { id: 1, email: 'alex@example.com', display_name: 'Alex', is_admin: false, is_local_owner: false }, permissions: [] },
}

describe('phones of one account', () => {
  const chapter = (n: number) => `${owl.url}/${n}`
  const info = { title: owl.title, cover: '', site: SITE, chapter: chapter(1) }
  const mine = () => loadReads()[owl.url]
  // Time passes around a sync, as what is sent is what changed since the last one.
  const sync = async () => {
    vi.setSystemTime(Date.now() + 1000)
    await syncPhone()
    vi.setSystemTime(Date.now() + 1000)
  }
  /** Each call is another phone, with its own empty storage. Returns what makes it the one in use. */
  const phone = () => {
    const m = new Map<string, string>()
    return () => void vi.stubGlobal('window', { localStorage: { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v) } })
  }
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    resetSessionForTests(signedIn)
    // Stands in for the PC, which merges by the same rules (merge_reads, tests/test_api_phone_sync.py).
    let pc = applyRows([], [], {}, {}, SITES)
    vi.stubGlobal('fetch', async (_url: string, init?: RequestInit) => {
      if (init?.method !== 'POST') return new Response(JSON.stringify(SITES))
      pc = applyRows((JSON.parse(String(init.body)) as { rows: Parameters<typeof applyRows>[0] }).rows, pc.tracked, pc.gone, pc.reads, SITES)
      return new Response(JSON.stringify({ rows: buildRows(pc.tracked, pc.gone, pc.reads, SITES, 0).map((r) => ({ ...r, seq: 1 })), seq: 1, reset: false }))
    })
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    resetSessionForTests()
  })

  it('add up what each of them read, also when one of them was cleared', async () => {
    const [first, cleared] = [phone(), phone()]
    first()
    for (let n = 1; n <= 60; n += 1) recordRead(owl.url, chapter(n))
    await sync()
    cleared()
    const opened = Date.now()
    recordOpen(owl.url, chapter(61), opened, { ...info, chapter: chapter(61) })
    recordRead(owl.url, chapter(61), opened)
    await sync()
    expect(readCount(mine())).toBe(61)
    first()
    await sync()
    expect(readCount(mine())).toBe(61)
    expect(historyRows(loadReads())).toMatchObject([{ url: owl.url, title: 'Owl Tales', chapter: chapter(61), at: opened }])
  })

  it('agree on a chapter marked unread and a bookmark taken off, and on one set again', async () => {
    const [first, second] = [phone(), phone()]
    const marks = () => [isRead(mine(), chapter(1)), isMarked(mine(), chapter(1)), isRead(mine(), chapter(2))]
    first()
    // From a phone whose clock is ahead.
    recordRead(owl.url, chapter(1), Date.now() + 60_000)
    recordRead(owl.url, chapter(2))
    toggleMark(owl.url, chapter(1))
    await sync()
    second()
    await sync()
    expect(marks()).toEqual([true, true, true])
    setRead(owl.url, [chapter(1)], false)
    toggleMark(owl.url, chapter(1))
    await sync()
    expect(marks()).toEqual([false, false, true])
    first()
    await sync()
    expect(marks()).toEqual([false, false, true])
    setRead(owl.url, [chapter(1)], true)
    toggleMark(owl.url, chapter(1))
    await sync()
    second()
    await sync()
    expect(marks()).toEqual([true, true, true])
  })
})

describe('syncPhone', () => {
  const CURSOR = 'baihe.pref.browse.phoneSync'
  const setup = () => {
    const m = new Map([['baihe.pref.browse.phoneTracked', JSON.stringify([owl])]])
    vi.stubGlobal('window', { localStorage: { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v) } })
    const posts: { since: number; now: number; rows: { key: string }[] }[] = []
    // Runs while the site list is on its way.
    const during = { sites: () => {} }
    const pc = { sites: SITES }
    vi.stubGlobal('fetch', async (_url: string, init?: RequestInit) => {
      if (init?.method !== 'POST') {
        during.sites()
        return new Response(JSON.stringify(pc.sites))
      }
      posts.push(JSON.parse(String(init.body)))
      return new Response(JSON.stringify({ rows: [], seq: 3, reset: false }))
    })
    return { m, posts, during, pc }
  }
  afterEach(() => {
    vi.unstubAllGlobals()
    resetSessionForTests()
  })

  it('sends what changed once /me has said who is signed in', async () => {
    const t = setup()
    resetSessionForTests(signedIn)
    await syncPhone()
    expect(t.posts.map((p) => p.rows.map((r) => r.key))).toEqual([['t:4:/s/owl']])
    expect(JSON.parse(t.m.get(CURSOR)!).seq).toBe(3)
  })

  it('starts over when the PC lists a site it did not list before', async () => {
    const t = setup()
    resetSessionForTests(signedIn)
    await syncPhone()
    t.pc.sites = [{ ...SITES[0], id: 9 }]
    await syncPhone()
    await syncPhone()
    expect(t.posts.map((p) => [p.since, p.rows.map((r) => r.key)])).toEqual([[0, ['t:4:/s/owl']], [0, ['t:9:/s/owl']], [3, []]])
  })

  it('says what time it is here, as the PC keeps every time by its own clock', async () => {
    const { posts } = setup()
    resetSessionForTests(signedIn)
    const before = Date.now()
    await syncPhone()
    expect(posts[0].now).toBeGreaterThanOrEqual(before)
  })

  it('sends nothing and leaves its cursor alone while the account is not known or has signed out', async () => {
    const t = setup()
    resetSessionForTests({ status: 'unavailable' })
    expect(await syncPhone()).toBe(false)
    resetSessionForTests(signedIn)
    markSignedOut(true)
    expect(await syncPhone()).toBe(false)
    resetSessionForTests(signedIn)
    t.during.sites = () => markSignedOut(true)
    expect(await syncPhone()).toBe(false)
    expect(getSession()).toMatchObject({ expired: true })
    expect(t.posts).toEqual([])
    expect(t.m.has(CURSOR)).toBe(false)
  })
})
