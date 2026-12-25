import { afterEach, describe, expect, it, vi } from 'vitest'

import { changeReads, historyRows, isMarked, loadReads, readCount, recordOpen, recordRead, resumeTarget, setRead, toggleMark, unreadChapters } from './phoneReads'

function stubStorage() {
  const data = new Map<string, string>()
  vi.stubGlobal('window', { localStorage: { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => { data.set(k, v) } } })
}
afterEach(() => { vi.unstubAllGlobals() })

const CHAPTERS = [{ url: 'c3' }, { url: 'c2' }, { url: 'c1' }]

describe('phoneReads', () => {
  it('keeps what was read per series and the chapter last opened', () => {
    stubStorage()
    recordRead('s1', 'c1', 10)
    recordOpen('s1', 'c2', 20)
    recordRead('s2', 'x', 30)
    const all = loadReads()
    expect(all.s1.read).toEqual({ c1: 10 })
    expect(all.s1.last).toBe('c2')
    expect(readCount(all.s2)).toBe(1)
  })

  it('counts unread chapters from the site total and never goes below zero', () => {
    stubStorage()
    recordRead('s1', 'c1', 10)
    expect(unreadChapters(loadReads().s1, 49)).toBe(48)
    expect(unreadChapters(loadReads().s1, 0)).toBe(0)
    expect(unreadChapters(undefined, 5)).toBe(5)
  })

  it('forgets the series read longest ago once there are too many', () => {
    stubStorage()
    for (let i = 0; i < 305; i++) recordRead(`s${i}`, 'c', i + 1)
    const all = loadReads()
    expect(Object.keys(all)).toHaveLength(300)
    expect(all.s0).toBeUndefined()
    expect(all.s304).toBeDefined()
  })

  it('resumes at the first unread chapter in reading order, whichever way the list runs', () => {
    stubStorage()
    expect(resumeTarget(CHAPTERS, -1, undefined)).toEqual({ index: 2, fresh: true })
    recordRead('s1', 'c1', 10)
    const reads = loadReads().s1
    expect(resumeTarget(CHAPTERS, -1, reads)).toEqual({ index: 1, fresh: false })
    expect(resumeTarget([...CHAPTERS].reverse(), 1, reads)).toEqual({ index: 1, fresh: false })
  })

  it('has nothing to resume once every chapter is read', () => {
    stubStorage()
    for (const c of CHAPTERS) recordRead('s1', c.url, 5)
    expect(resumeTarget(CHAPTERS, -1, loadReads().s1)).toBeNull()
  })
})

describe('a series moved to another site', () => {
  const info = { title: 'Owl Tales', cover: '', site: { name: 'Site A', url: 'https://a.example/list', lang: 'en' }, chapter: 'c1' }
  const listed = () => historyRows(loadReads()).map((r) => r.url)

  it('is not in History, until a chapter is opened there again', () => {
    stubStorage()
    recordOpen('s1', 'c1', 10, info)
    recordOpen('s2', 'c1', 5, info)
    expect(listed()).toEqual(['s1', 's2'])
    changeReads((all) => ({ ...all, s1: { ...all.s1, movedTo: 's9' } }))
    expect(loadReads().s1.movedTo).toBe('s9')
    expect(listed()).toEqual(['s2'])
    // Marking a chapter by hand is not reading there.
    setRead('s1', ['c2'], true, 20)
    expect(listed()).toEqual(['s2'])
    recordOpen('s1', 'c2', 30)
    expect(listed()).toEqual(['s1', 's2'])
  })
})

describe('setRead and toggleMark', () => {
  it('marks chapters read or unread and bookmarks them without touching what was last opened', () => {
    stubStorage()
    recordOpen('s', 'c1', 10)
    setRead('s', ['c1', 'c2'], true, 20)
    expect(Object.keys(loadReads().s.read)).toEqual(['c1', 'c2'])
    setRead('s', ['c1'], false)
    expect(Object.keys(loadReads().s.read)).toEqual(['c2'])
    expect(loadReads().s.lastAt).toBe(10)
    toggleMark('s', 'c2')
    expect(isMarked(loadReads().s, 'c2')).toBe(true)
    toggleMark('s', 'c2')
    expect(isMarked(loadReads().s, 'c2')).toBe(false)
  })

  it('dates a change after what it takes back, also when that came from a clock ahead of this one', () => {
    stubStorage()
    setRead('s', ['c1'], true, 1000)
    setRead('s', ['c1'], false, 400)
    expect(loadReads().s.unread).toEqual({ c1: 1001 })
    recordRead('s', 'c1', 500)
    expect(loadReads().s.read).toEqual({ c1: 1002 })
    recordRead('s', 'c1', 600)
    setRead('s', ['c1'], false, 700)
    expect(loadReads().s.unread).toEqual({ c1: 1003 })
  })
})
