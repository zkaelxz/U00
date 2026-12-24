import { describe, expect, it } from 'vitest'

import { writePref } from '../../hooks/usePersistedState'
import { canReadInApp, loadReadList, neighbours, pagesAhead, READ_AHEAD, loadLastRead, listWebReads, saveLastRead, saveReadInfo, saveReadList } from './sourceReadLogic'

const memory = () => {
  const data = new Map<string, string>()
  return { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, v), removeItem: (k: string) => void data.delete(k) }
}

describe('reading a source chapter in the app', () => {
  it('offers Read only for the sites the server reads', () => {
    expect(canReadInApp('mangak')).toBe(true)
    expect(canReadInApp('rawkuma')).toBe(true)
    expect(canReadInApp('baozimh')).toBe(false)
  })

  it('finds the chapters around the open one from the order the series panel saved', () => {
    const storage = memory()
    saveReadList(storage, 'mangak', 's', [{ id: 'c1', title: 'One' }, { id: 'c2', title: 'Two' }, { id: 'c3', title: 'Three' }])
    const list = loadReadList(storage, 'mangak', 's')
    expect(neighbours(list, 'c2')).toEqual({ prev: list[0], next: list[2], title: 'Two' })
    expect(neighbours(list, 'c1').prev).toBeNull()
    expect(neighbours(list, 'c3').next).toBeNull()
    expect(neighbours([], 'c9')).toEqual({ prev: null, next: null, title: 'c9' })
  })

  it('ignores a saved list that is damaged', () => {
    const storage = memory()
    writePref(storage, 'sources.readList.mangak/s', [{ id: 5 }, null, { id: 'ok', title: 'Ok' }])
    expect(loadReadList(storage, 'mangak', 's')).toEqual([{ id: 'ok', title: 'Ok' }])
  })

  it('asks for the next few pages and no further than the last', () => {
    expect(pagesAhead(1, 20)).toHaveLength(READ_AHEAD)
    expect(pagesAhead(1, 20)[0]).toBe(2)
    expect(pagesAhead(19, 20)).toEqual([20])
    expect(pagesAhead(20, 20)).toEqual([])
  })
})

describe('last read place', () => {
  it('keeps the chapter and page a series was last read at, per series', () => {
    const s = memory()
    saveLastRead(s, 'rawkuma', 's1', { chapter: 'c2', page: 4 })
    expect(loadLastRead(s, 'rawkuma', 's1')).toEqual({ chapter: 'c2', page: 4 })
    expect(loadLastRead(s, 'rawkuma', 's2')).toBeNull()
  })

  it('ignores a malformed saved place', () => {
    const s = memory()
    s.setItem('baihe.pref.sources.lastRead.rawkuma/s1', JSON.stringify({ chapter: '', page: 0 }))
    expect(loadLastRead(s, 'rawkuma', 's1')).toBeNull()
  })
})

describe('what Read online lists', () => {
  const memory = () => {
    const data = new Map<string, string>()
    return {
      get length() { return data.size },
      key: (i: number) => [...data.keys()][i] ?? null,
      getItem: (k: string) => data.get(k) ?? null,
      setItem: (k: string, v: string) => void data.set(k, v),
      removeItem: (k: string) => void data.delete(k),
    }
  }

  it('lists web reads newest first, with the title and site left by the series page', () => {
    const s = memory()
    saveReadInfo(s, 'mangak', 'a/b', { title: 'Owl Tales', site: 'MangaK' })
    saveLastRead(s, 'mangak', 'a/b', { chapter: 'c1', page: 2 }, 100)
    saveLastRead(s, 'rawkuma', 'x', { chapter: 'c9', page: 1 }, 200)
    expect(listWebReads(s)).toEqual([
      { source: 'rawkuma', series: 'x', chapter: 'c9', page: 1, at: 200, title: 'x', site: 'rawkuma' },
      { source: 'mangak', series: 'a/b', chapter: 'c1', page: 2, at: 100, title: 'Owl Tales', site: 'MangaK' },
    ])
  })

  it('leaves out places saved before reads were timed', () => {
    const s = memory()
    s.setItem('baihe.pref.sources.lastRead.mangak/old', JSON.stringify({ chapter: 'c1', page: 2 }))
    expect(listWebReads(s)).toEqual([])
    expect(loadLastRead(s, 'mangak', 'old')).toEqual({ chapter: 'c1', page: 2 })
  })
})
