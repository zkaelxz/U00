import { describe, expect, it } from 'vitest'

import { writePref } from '../../hooks/usePersistedState'
import { canReadInApp, loadReadList, neighbours, pagesAhead, READ_AHEAD, loadLastRead, saveLastRead, saveReadList, holdsPicture } from './sourceReadLogic'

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

describe('the long strip', () => {
  it('never asks for more pages at once than the PC lets wait', () => {
    // _MAX_WAITING_PER_OWNER in services/sources_reader_service.py; a ninth is refused and shows as a broken page.
    const cap = 8
    for (let current = 1; current <= 40; current++) {
      const held = Array.from({ length: 40 }, (_, i) => i + 1).filter((n) => holdsPicture(n, current))
      const asked = new Set([...held, ...pagesAhead(current, 40)])
      expect(asked.size).toBeLessThanOrEqual(cap)
      expect(held).toContain(current)
    }
  })
})
