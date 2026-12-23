import { afterEach, describe, expect, it, vi } from 'vitest'

import { readPref } from './hooks/usePersistedState'
import { loadReads, parseReads, type PhoneReads } from './phoneReads'
import { GONE_KEY, TRACKED_KEY, parseGone, parseTracked, untrack, type TrackedPhoneSeries } from './phoneTracked'

afterEach(() => vi.unstubAllGlobals())

function stubStorage(values: Record<string, unknown>) {
  const data = new Map(Object.entries(values).map(([k, v]) => [`baihe.pref.${k}`, JSON.stringify(v)]))
  const storage = { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => { data.set(k, v) } }
  vi.stubGlobal('window', { localStorage: storage })
  return { storage, stored: (k: string) => JSON.parse(data.get(`baihe.pref.${k}`)!) }
}

const site = { name: 'Site A', url: 'https://a.example/list', lang: 'en' }
const owl: TrackedPhoneSeries = { url: 'https://a.example/s/owl', title: 'Owl Tales', cover: '', site, known: 12, lastRead: '', at: 100 }
const reads: PhoneReads = {
  [owl.url]: { read: { 'https://a.example/s/owl/1': 5 }, last: 'https://a.example/s/owl/1', lastAt: 5, at: 9, marked: { x: true },
    info: { title: 'Owl Tales', cover: '', site, chapter: 'c' } },
}

describe('stored phone preferences', () => {
  it('reads valid data back unchanged', () => {
    stubStorage({ [TRACKED_KEY]: [owl], 'browse.phoneReads': reads, [GONE_KEY]: { a: 1 } })
    expect(parseTracked([owl])).toEqual([owl])
    expect(loadReads()).toEqual(reads)
    expect(parseGone({ a: 1 })).toEqual({ a: 1 })
  })

  it('falls back when the stored value is the wrong kind of thing', () => {
    const { storage } = stubStorage({ [TRACKED_KEY]: { owl }, [GONE_KEY]: [1], 'browse.phoneReads': [reads] })
    expect(readPref(storage, TRACKED_KEY, [], parseTracked)).toEqual([])
    expect(readPref(storage, GONE_KEY, {}, parseGone)).toEqual({})
    expect(loadReads()).toEqual({})
  })

  it('leaves out only the entries of an old or damaged shape', () => {
    const renamed = { ...owl, url: 'https://a.example/s/fox', known: undefined, chapters: 3 }
    expect(parseTracked([renamed, null, 'x', owl, { ...owl, site: {} }])).toEqual([owl])
    expect(parseReads({ a: { seen: {} }, b: reads[owl.url] })).toEqual({ b: reads[owl.url] })
    expect(parseGone({ a: 'yesterday', b: 2 })).toEqual({ b: 2 })
  })

  it('keeps read marks when only the History details are bad', () => {
    const { info, ...marks } = reads[owl.url]
    expect(parseReads({ a: { ...marks, info: { ...info, site: null } } })).toEqual({ a: marks })
  })

  it('keeps only the 300 latest removals', () => {
    const old = Object.fromEntries(Array.from({ length: 300 }, (_, i) => [`https://a.example/s/${i}`, i + 1]))
    const { stored } = stubStorage({ [GONE_KEY]: old })
    untrack([owl], owl.url)
    const gone = stored(GONE_KEY)
    expect(Object.keys(gone)).toHaveLength(300)
    expect(gone[owl.url]).toBeGreaterThan(300)
    expect(gone['https://a.example/s/0']).toBeUndefined()
  })
})
