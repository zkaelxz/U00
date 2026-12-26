import { describe, expect, it } from 'vitest'

import { writePref } from '../../hooks/usePersistedState'
import { canReadInApp, holdsPicture, loadReadList, neighbours, pagesAhead, READ_AHEAD, loadLastRead, listWebReads, moveLastRead, saveLastRead, saveReadInfo, saveReadList, undoMoveLastRead } from './sourceReadLogic'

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

describe('a moved series', () => {
  const from = { source: 'old', series_id: 'o1' }
  const to = { source: 'new', series_id: 'n1' }
  const done = { migration_id: 7, pairs: [{ old_chapter_id: 'a1', new_chapter_id: 'b1' }, { old_chapter_id: 'a2', new_chapter_id: 'b2' }] }
  const info = { title: 'Owl Tales', site: 'New Site' }

  it('takes the reading place to the matching chapter at the same page and keeps the old one for undo', () => {
    const s = memory()
    saveLastRead(s, 'old', 'o1', { chapter: 'a2', page: 4 }, 500)
    moveLastRead(s, from, to, done, info)
    expect(loadLastRead(s, 'new', 'n1')).toEqual({ chapter: 'b2', page: 4 })
    expect(loadLastRead(s, 'old', 'o1')).toBeNull()
    undoMoveLastRead(s, to, 7)
    expect(loadLastRead(s, 'old', 'o1')).toEqual({ chapter: 'a2', page: 4 })
    expect(loadLastRead(s, 'new', 'n1')).toBeNull()
    // Neither the move nor its undo is a read.
    expect(listWebReads(s).map((r) => [r.source, r.at])).toEqual([['old', 500]])
  })

  it('names the series and its chapters on the new site, which may never have been opened here', () => {
    const s = memory()
    saveReadList(s, 'old', 'o1', [{ id: 'a1', title: 'Ch. 1' }, { id: 'a2', title: 'Ch. 2' }, { id: 'a9', title: 'Ch. 9' }])
    saveLastRead(s, 'old', 'o1', { chapter: 'a2', page: 4 }, 500)
    moveLastRead(s, from, to, done, info)
    expect(listWebReads(s)).toEqual([{ chapter: 'b2', page: 4, source: 'new', series: 'n1', at: 500, title: 'Owl Tales', site: 'New Site' }])
    expect(loadReadList(s, 'new', 'n1')).toEqual([{ id: 'b1', title: 'Ch. 1' }, { id: 'b2', title: 'Ch. 2' }])
  })

  it('keeps the place and the chapter list of someone who already read on at the new site', () => {
    const s = memory()
    saveReadList(s, 'old', 'o1', [{ id: 'a2', title: 'Ch. 2' }])
    saveLastRead(s, 'old', 'o1', { chapter: 'a2', page: 4 }, 500)
    saveReadList(s, 'new', 'n1', [{ id: 'b2', title: 'Ch. 2' }, { id: 'b3', title: 'Ch. 3' }])
    saveLastRead(s, 'new', 'n1', { chapter: 'b3', page: 1 }, 900)
    moveLastRead(s, from, to, done, info)
    expect(loadLastRead(s, 'new', 'n1')).toEqual({ chapter: 'b3', page: 1 })
    expect(loadReadList(s, 'new', 'n1')).toHaveLength(2)
    expect(loadLastRead(s, 'old', 'o1')).toBeNull()
    undoMoveLastRead(s, to, 7)
    expect(loadLastRead(s, 'old', 'o1')).toEqual({ chapter: 'a2', page: 4 })
    expect(loadLastRead(s, 'new', 'n1')).toEqual({ chapter: 'b3', page: 1 })
  })

  it('leaves a place reached since the move alone when the move is undone', () => {
    const s = memory()
    saveLastRead(s, 'old', 'o1', { chapter: 'a2', page: 4 }, 500)
    moveLastRead(s, from, to, done, info)
    saveLastRead(s, 'new', 'n1', { chapter: 'b9', page: 1 }, 900)
    undoMoveLastRead(s, to, 7)
    expect(loadLastRead(s, 'old', 'o1')).toEqual({ chapter: 'a2', page: 4 })
    expect(loadLastRead(s, 'new', 'n1')).toEqual({ chapter: 'b9', page: 1 })
    // A second undo has nothing left to put back.
    saveLastRead(s, 'old', 'o1', { chapter: 'a3', page: 1 }, 950)
    undoMoveLastRead(s, to, 7)
    expect(loadLastRead(s, 'old', 'o1')).toEqual({ chapter: 'a3', page: 1 })
  })

  it('puts back the place of a chapter the new site did not have', () => {
    const s = memory()
    saveLastRead(s, 'old', 'o1', { chapter: 'a9', page: 2 })
    moveLastRead(s, from, to, done, info)
    undoMoveLastRead(s, to, 7)
    expect(loadLastRead(s, 'old', 'o1')).toEqual({ chapter: 'a9', page: 2 })
  })

  it('undoes nothing it kept no place for', () => {
    const s = memory()
    undoMoveLastRead(s, to, 7)
    s.setItem('baihe.pref.sources.moveUndo.7', '{"source":5}')
    undoMoveLastRead(s, to, 7)
    expect(loadLastRead(s, 'old', 'o1')).toBeNull()
  })

  it('leaves the new series without a place when the chapter has no match', () => {
    const s = memory()
    saveLastRead(s, 'old', 'o1', { chapter: 'a9', page: 2 })
    moveLastRead(s, from, to, done, info)
    expect(loadLastRead(s, 'new', 'n1')).toBeNull()
    expect(s.getItem('baihe.pref.sources.moveUndo.7')).toContain('a9')
  })

  it('writes nothing for a series never read here', () => {
    const s = memory()
    moveLastRead(s, from, to, done, info)
    expect(s.getItem('baihe.pref.sources.moveUndo.7')).toBeNull()
    expect(s.getItem('baihe.pref.sources.lastRead.old/o1')).toBeNull()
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
