import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { PhoneChapter } from './phoneList'
import { comparePhone, movePhoneSeries, movedFrom, readOfThese, readingOrder, undoPhoneMove, type PhoneTarget } from './phoneMigrate'
import { historyRows, isMarked, isRead, loadReads, recordOpen, toggleMark, type PhoneReads } from './phoneReads'
import { readCachedSeries } from './phoneSeriesCache'
import { GONE_KEY, TRACKED_KEY, type TrackedPhoneSeries } from './phoneTracked'

vi.mock('./phoneSeriesCache', () => ({ readCachedSeries: vi.fn(async () => null) }))

const DAY = 24 * 3600 * 1000
const site = (name: string) => ({ name: `Site ${name.toUpperCase()}`, url: `https://${name}.example/list`, lang: 'en' })
const old = (n: number) => `https://a.example/s/owl/${n}`
const fresh = (n: number) => `https://b.example/t/owl/${n}`
const chapters = (url: (n: number) => string, ...numbers: number[]): PhoneChapter[] => numbers.map((n) => ({ url: url(n), title: `Ch. ${n}`, badge: '' }))
const pairs = (...numbers: number[]) => new Map(numbers.map((n) => [old(n), fresh(n)]))

const owl: TrackedPhoneSeries = { url: 'https://a.example/s/owl', title: 'Owl Tales', cover: 'https://a.example/c.jpg', site: site('a'), known: 4, lastRead: old(3), at: 100 }
const target: PhoneTarget = { url: 'https://b.example/t/owl', title: 'The Owl Tales', cover: 'https://b.example/c.jpg', site: site('b'), known: 6 }
// Read to chapter 3 of 4, with chapter 2 bookmarked.
const READS: PhoneReads = {
  [owl.url]: {
    read: { [old(1)]: 10, [old(2)]: 20, [old(3)]: 30 }, marked: { [old(2)]: true }, last: old(3), lastAt: 30, at: 40,
    info: { title: 'Owl Tales', cover: owl.cover, site: owl.site, chapter: old(3) },
  },
}

let data: Map<string, string>
const stored = <T,>(key: string): T => JSON.parse(data.get(`baihe.pref.${key}`) ?? 'null') as T
const tracked = () => stored<TrackedPhoneSeries[]>(TRACKED_KEY)
function phone(reads: PhoneReads = READS, series = [owl]) {
  data = new Map([[`baihe.pref.${TRACKED_KEY}`, JSON.stringify(series)], ['baihe.pref.browse.phoneReads', JSON.stringify(reads)]])
}

beforeEach(() => {
  phone()
  vi.stubGlobal('window', { localStorage: { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, v) } })
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.mocked(readCachedSeries).mockReset().mockResolvedValue(null)
})

describe('moving a series on the phone', () => {
  it('carries what was read and bookmarked to the paired chapters, with the times it had', () => {
    movePhoneSeries(owl, target, { pairs: pairs(1, 2, 3) }, 1000)
    expect(loadReads()[target.url]).toMatchObject({
      read: { [fresh(1)]: 10, [fresh(2)]: 20, [fresh(3)]: 30 }, marked: { [fresh(2)]: true }, last: fresh(3), lastAt: 30, at: 1000,
    })
    expect(tracked()).toEqual([{ ...target, lastRead: fresh(3), at: 1000 }])
  })

  it('leaves behind what has no chapter on the new site, and deletes none of it', () => {
    movePhoneSeries(owl, target, { pairs: pairs(1, 4) }, 1000)
    expect(loadReads()[target.url]).toMatchObject({ read: { [fresh(1)]: 10 }, marked: {}, last: '', lastAt: 30 })
    expect(tracked()[0].lastRead).toBe('')
    expect(loadReads()[owl.url]).toMatchObject({ read: READS[owl.url].read, marked: READS[owl.url].marked, last: old(3) })
  })

  it('lists the series once in History, at the new site and the time it was last read', () => {
    movePhoneSeries(owl, target, { pairs: pairs(1, 2, 3) }, 1000)
    expect(historyRows(loadReads()).map((r) => [r.url, r.title, r.site.name, r.chapter, r.at])).toEqual([[target.url, 'The Owl Tales', 'Site B', fresh(3), 30]])
  })

  it('stops the old series in a way the PC keeps its marks: they changed after it was stopped', () => {
    movePhoneSeries(owl, target, { pairs: pairs(1) }, 1000)
    const stopped = stored<Record<string, number>>(GONE_KEY)[owl.url]
    expect(stopped).toBe(1000)
    expect(loadReads()[owl.url].at).toBeGreaterThan(stopped)
  })

  it('takes the chapters the person says they read when none could be paired', () => {
    movePhoneSeries(owl, target, { pairs: new Map(), upTo: chapters(fresh, 1, 2, 3) }, 1000)
    const here = loadReads()[target.url]
    expect([1, 2, 3, 4].map((n) => isRead(here, fresh(n)))).toEqual([true, true, true, false])
    expect(here.read[fresh(1)]).toBe(1000)
    expect(here).toMatchObject({ last: fresh(3), lastAt: 30 })
    expect(tracked()[0].lastRead).toBe(fresh(3))
  })

  it('goes on from the later of the two places when the new site was opened before', () => {
    phone({ ...READS, [target.url]: { read: { [fresh(1)]: 5 }, last: fresh(1), lastAt: 5, at: 5 } })
    movePhoneSeries(owl, target, { pairs: pairs(1, 2, 3) }, 1000)
    expect(loadReads()[target.url]).toMatchObject({ last: fresh(3), lastAt: 30 })
    expect(historyRows(loadReads())).toMatchObject([{ url: target.url, chapter: fresh(3), at: 30 }])
  })

  it('keeps what was already read on the new site', () => {
    phone({ ...READS, [target.url]: { read: { [fresh(3)]: 500, [fresh(5)]: 510 }, last: fresh(5), lastAt: 510, at: 510, marked: { [fresh(5)]: true } } })
    movePhoneSeries(owl, target, { pairs: pairs(1, 2, 3) }, 1000)
    expect(loadReads()[target.url]).toMatchObject({
      read: { [fresh(1)]: 10, [fresh(2)]: 20, [fresh(3)]: 500, [fresh(5)]: 510 }, marked: { [fresh(2)]: true, [fresh(5)]: true }, last: fresh(5), lastAt: 510,
    })
  })

  it('moves a series that was tracked but never opened, and can still put it back', () => {
    const unopened = { ...owl, lastRead: '' }
    phone({}, [unopened])
    movePhoneSeries(unopened, target, { pairs: pairs(1) }, 1000)
    expect(historyRows(loadReads())).toEqual([])
    undoPhoneMove(owl.url, target.url, 5000)
    expect(tracked()).toEqual([{ ...unopened, at: 5000 }])
  })
})

describe('undoing a move on the phone', () => {
  const history = () => historyRows(loadReads()).map((r) => r.url)

  it('tracks the old series again as it was, and Recently read lists it alone', () => {
    movePhoneSeries(owl, target, { pairs: pairs(1, 2, 3) }, 1000)
    undoPhoneMove(owl.url, target.url, 5000)
    expect(tracked()).toEqual([{ ...owl, at: 5000 }])
    expect(history()).toEqual([owl.url])
    expect(loadReads()[owl.url]).toMatchObject({ read: READS[owl.url].read, marked: READS[owl.url].marked, last: old(3), lastAt: 30 })
    expect(movedFrom(loadReads(), target.url, 5000)).toBeNull()
  })

  it('stops the new series in a way the PC keeps its marks', () => {
    movePhoneSeries(owl, target, { pairs: pairs(1) }, 1000)
    undoPhoneMove(owl.url, target.url, 5000)
    expect(stored<Record<string, number>>(GONE_KEY)[target.url]).toBe(5000)
    expect(loadReads()[target.url].at).toBeGreaterThan(5000)
    expect(loadReads()[owl.url].at).toBe(5000)
  })

  it('deletes nothing on the new site: neither what was there before the move nor what was done since', () => {
    phone({ ...READS, [target.url]: { read: { [fresh(5)]: 4 }, marked: { [fresh(5)]: true }, last: fresh(5), lastAt: 4, at: 5 } })
    movePhoneSeries(owl, target, { pairs: pairs(1, 2, 3) }, 1000)
    toggleMark(target.url, fresh(6))
    undoPhoneMove(owl.url, target.url, Date.now())
    const here = loadReads()[target.url]
    expect(here.read[fresh(5)]).toBe(4)
    expect([5, 6].map((n) => isMarked(here, fresh(n)))).toEqual([true, true])
  })

  it('keeps the new series in Recently read once a chapter was opened there', () => {
    movePhoneSeries(owl, target, { pairs: pairs(1, 2, 3) }, 1000)
    recordOpen(target.url, fresh(4), 2000)
    undoPhoneMove(owl.url, target.url, 5000)
    expect(history()).toEqual([target.url, owl.url])
    expect(loadReads()[target.url]).toMatchObject({ last: fresh(4), lastAt: 2000 })
  })

  it('is offered on the new series only, for 30 days', () => {
    movePhoneSeries(owl, target, { pairs: pairs(1) }, 1000)
    expect(movedFrom(loadReads(), target.url, 2000)).toMatchObject({ url: owl.url, title: 'Owl Tales', site: 'Site A' })
    expect(movedFrom(loadReads(), owl.url, 2000)).toBeNull()
    expect(movedFrom(loadReads(), target.url, 1000 + 29 * DAY)).not.toBeNull()
    expect(movedFrom(loadReads(), target.url, 1000 + 31 * DAY)).toBeNull()
  })

  it('goes back one move at a time when the series was moved on', () => {
    const third: PhoneTarget = { url: 'https://c.example/w/owl', title: 'Owls', cover: '', site: site('c'), known: 5 }
    movePhoneSeries(owl, target, { pairs: pairs(1, 2, 3) }, 1000)
    movePhoneSeries(tracked()[0], third, { pairs: new Map([[fresh(3), `${third.url}/3`]]) }, 2000)
    expect(movedFrom(loadReads(), target.url, 3000)).toBeNull()
    expect(movedFrom(loadReads(), third.url, 3000)?.url).toBe(target.url)
    undoPhoneMove(target.url, third.url, 3000)
    expect(movedFrom(loadReads(), target.url, 4000)?.url).toBe(owl.url)
    undoPhoneMove(owl.url, target.url, 4000)
    expect(tracked()).toEqual([{ ...owl, at: 4000 }])
    expect(history()).toEqual([owl.url])
  })

  it('works for a series that was moved back by hand, whose first marks stay', () => {
    movePhoneSeries(owl, target, { pairs: pairs(1, 2, 3) }, 1000)
    const back = new Map([...pairs(1, 2, 3)].map(([a, b]) => [b, a]))
    movePhoneSeries(tracked()[0], { url: owl.url, title: owl.title, cover: owl.cover, site: owl.site, known: 4 }, { pairs: back }, 2000)
    expect(movedFrom(loadReads(), target.url, 3000)).toBeNull()
    expect(history()).toEqual([owl.url])
    undoPhoneMove(target.url, owl.url, 3000)
    expect(tracked().map((t) => t.url)).toEqual([target.url])
    expect(history()).toEqual([target.url])
    expect(loadReads()[owl.url]).toMatchObject({ read: READS[owl.url].read, marked: READS[owl.url].marked })
  })
})

describe('comparing with the open series', () => {
  const answer = (body: unknown) => {
    const sent: unknown[] = []
    vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
      sent.push([url, JSON.parse(String(init?.body))])
      return new Response(JSON.stringify(body))
    })
    return sent
  }

  it('pairs the kept list of the old series with the open one, and counts what would come along', async () => {
    vi.mocked(readCachedSeries).mockResolvedValue({ url: owl.url, at: 1, series: { title: '', cover: '', summary: '', total: 0, chapters: chapters(old, 4, 3, 2, 1) } })
    const sent = answer({ pairs: [[1, 1], [2, 0]], old_only: [0, 3], new_only: [2] })
    const review = await comparePhone(owl.url, chapters(fresh, 2, 3, 5))
    expect(sent).toEqual([['/api/sources/chapters/match', { old: ['Ch. 4', 'Ch. 3', 'Ch. 2', 'Ch. 1'], new: ['Ch. 2', 'Ch. 3', 'Ch. 5'] }]])
    expect(review.pairs).toEqual(pairs(3, 2))
    expect(review.lists).toEqual({ matched: chapters(old, 3, 2), only_old: chapters(old, 4, 1), new: chapters(fresh, 5) })
    expect(review.read).toEqual({ total: 3, carried: 2 })
    expect(review.marked).toEqual({ total: 1, carried: 1 })
  })

  it('asks the PC nothing when the old list is gone, and still knows how much was read', async () => {
    const sent = answer({})
    expect(await comparePhone(owl.url, chapters(fresh, 1, 2))).toEqual({
      lists: null, pairs: new Map(), read: { total: 3, carried: 0 }, marked: { total: 1, carried: 0 },
    })
    expect(sent).toEqual([])
  })

  it('puts the chapters in the order they are read, whichever way the site lists them', () => {
    expect(readingOrder(chapters(fresh, 3, 2, 1))).toEqual(chapters(fresh, 1, 2, 3))
    expect(readingOrder(chapters(fresh, 1, 2, 3))).toEqual(chapters(fresh, 1, 2, 3))
  })

  it('starts "read up to" at as many chapters as were read, counting the ones a list left out', () => {
    expect(readOfThese(2, chapters(fresh, 3, 2, 1), 3)).toBe(2)
    expect(readOfThese(9, chapters(fresh, 3, 2, 1), 3)).toBe(3)
    // Only the newest three of 100 are loaded: someone who read 2, or 98, has read none, or one, of these.
    expect(readOfThese(2, chapters(fresh, 100, 99, 98), 100)).toBe(0)
    expect(readOfThese(98, chapters(fresh, 100, 99, 98), 100)).toBe(1)
    // The oldest three of 100.
    expect(readOfThese(2, chapters(fresh, 1, 2, 3), 100)).toBe(2)
  })
})
