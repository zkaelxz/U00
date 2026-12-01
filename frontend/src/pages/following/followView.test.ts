import { describe, expect, it } from 'vitest'

import { applyView, DEFAULT_VIEW, type FollowItem } from './followView'

const item = (title: string, unread: number, started: boolean, order: number): FollowItem => ({ title, unread, started, order })
const LIST = [item('Salt Road', 0, true, 0), item('Moon Garden', 3, false, 1), item('Quiet Orchard', 2, true, 2)]
const titles = (l: FollowItem[]) => l.map((i) => i.title)

describe('applyView', () => {
  it('puts the series with the most unread chapters first by default', () => {
    expect(titles(applyView(LIST, DEFAULT_VIEW, ''))).toEqual(['Moon Garden', 'Quiet Orchard', 'Salt Road'])
  })

  it('sorts alphabetically and turns the order around', () => {
    expect(titles(applyView(LIST, { ...DEFAULT_VIEW, sort: 'alpha', desc: false }, ''))).toEqual(['Moon Garden', 'Quiet Orchard', 'Salt Road'])
    expect(titles(applyView(LIST, { ...DEFAULT_VIEW, sort: 'alpha', desc: true }, ''))).toEqual(['Salt Road', 'Quiet Orchard', 'Moon Garden'])
  })

  it('sorts by the order they were followed, newest first when turned around', () => {
    expect(titles(applyView(LIST, { ...DEFAULT_VIEW, sort: 'added', desc: false }, ''))).toEqual(['Salt Road', 'Moon Garden', 'Quiet Orchard'])
    expect(titles(applyView(LIST, { ...DEFAULT_VIEW, sort: 'added', desc: true }, ''))).toEqual(['Quiet Orchard', 'Moon Garden', 'Salt Road'])
  })

  it('sorts by when a chapter was last read, newest first, and puts never-read series last', () => {
    const read = [{ ...item('Salt Road', 0, true, 0), lastRead: 5 }, { ...item('Moon Garden', 3, false, 1) }, { ...item('Quiet Orchard', 2, true, 2), lastRead: 9 }]
    expect(titles(applyView(read, { ...DEFAULT_VIEW, sort: 'lastread' }, ''))).toEqual(['Quiet Orchard', 'Salt Road', 'Moon Garden'])
  })

  it('filters to unread and started series', () => {
    expect(titles(applyView(LIST, { ...DEFAULT_VIEW, onlyUnread: true }, ''))).toEqual(['Moon Garden', 'Quiet Orchard'])
    expect(titles(applyView(LIST, { ...DEFAULT_VIEW, onlyStarted: true, sort: 'alpha', desc: false }, ''))).toEqual(['Quiet Orchard', 'Salt Road'])
  })

  it('searches the title without caring about case or spaces around it', () => {
    expect(titles(applyView(LIST, DEFAULT_VIEW, '  ORCHARD '))).toEqual(['Quiet Orchard'])
  })

  it('holds a random order until the seed changes, and keeps every series', () => {
    const view = { ...DEFAULT_VIEW, sort: 'random' as const }
    expect(titles(applyView(LIST, view, ''))).toEqual(titles(applyView(LIST, view, '')))
    expect(titles(applyView(LIST, view, '')).slice().sort()).toEqual(['Moon Garden', 'Quiet Orchard', 'Salt Road'])
  })
})
