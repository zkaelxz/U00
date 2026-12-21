import { afterEach, describe, expect, it, vi } from 'vitest'

import { getSession, markSignedOut, resetSessionForTests, type SessionState } from './hooks/useSession'
import { applyRows, buildRows, locate, syncPhone } from './phoneSync'
import type { TrackedPhoneSeries } from './phoneTracked'
import type { PhoneReads } from './phoneReads'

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
      ['t:4:/s/owl', 'tracked', false], ['t:4:/s/fox', 'tracked', true], ['r:4:/s/owl', 'reads', false]])
    const all = rows.map((r) => r.payload).join('')
    expect(all).not.toContain('a.example')
    expect(all).not.toContain('c.jpg')
    expect(JSON.parse(rows[2].payload).read).toEqual({ '/s/owl/1': 5 })
  })

  it('skips what was already sent and series from a site that is not saved', () => {
    const other = { ...owl, url: 'https://zzz.example/s/x' }
    expect(buildRows([owl, other], {}, {}, SITES, 100)).toEqual([])
    expect(buildRows([other], {}, {}, SITES, 0)).toEqual([])
  })

  it('keeps a long read list under the size limit', () => {
    const read = Object.fromEntries(Array.from({ length: 3000 }, (_, i) => [`https://a.example/s/owl/${i}`, i + 1]))
    const [row] = buildRows([], {}, { [owl.url]: { read, last: '', lastAt: 1, at: 5 } }, SITES, 0)
    expect(new TextEncoder().encode(row.payload).length).toBeLessThanOrEqual(30_000)
    expect(Object.keys(JSON.parse(row.payload).read).length).toBeGreaterThan(0)
  })
})

describe('buildRows limits', () => {
  it('keeps back a path the PC would refuse, and a long list of CJK-titled marks stays under the byte limit', () => {
    const spaced = { ...owl, url: 'https://a.example/s/has space' }
    expect(buildRows([spaced], {}, {}, SITES, 0)).toEqual([])
    const long = { ...owl, url: `https://a.example/${'a'.repeat(600)}` }
    expect(buildRows([long], {}, {}, SITES, 0)).toEqual([])
    const read = Object.fromEntries(Array.from({ length: 3000 }, (_, i) => [`https://a.example/s/owl/${i}`, i + 1]))
    const [row] = buildRows([], {}, { [owl.url]: { read, last: '', lastAt: 1, at: 5, info: { title: '日本語'.repeat(50), cover: '', site: SITE, chapter: '' } } }, SITES, 0)
    expect(new TextEncoder().encode(row.payload).length).toBeLessThanOrEqual(30_000)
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
    expect(out.reads[owl.url]).toMatchObject({ read: { 'https://a.example/s/owl/1': 5 }, marked: { 'https://a.example/s/owl/2': true } })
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

describe('syncPhone', () => {
  const signedIn: SessionState = {
    status: 'ready',
    me: { auth_enabled: true, signed_in: true, sign_in_configured: true, zone: 'internet', user: { id: 1, email: 'alex@example.com', display_name: 'Alex', is_admin: false, is_local_owner: false }, permissions: [] },
  }
  const CURSOR = 'baihe.pref.browse.phoneSync'
  const setup = () => {
    const m = new Map([['baihe.pref.browse.phoneTracked', JSON.stringify([owl])]])
    vi.stubGlobal('window', { localStorage: { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v) } })
    const posts: { rows: { key: string }[] }[] = []
    // Runs while the site list is on its way.
    const during = { sites: () => {} }
    vi.stubGlobal('fetch', async (_url: string, init?: RequestInit) => {
      if (init?.method !== 'POST') {
        during.sites()
        return new Response(JSON.stringify(SITES))
      }
      posts.push(JSON.parse(String(init.body)))
      return new Response(JSON.stringify({ rows: [], seq: 3, reset: false }))
    })
    return { m, posts, during }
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
