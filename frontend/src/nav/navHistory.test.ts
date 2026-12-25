import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { noteSeriesTitles, noteTitleOrigin, titleOrigin } from './navHistory'

// One browser history entry per address; going somewhere new starts an entry with no state, as the browser does.
let entries: Record<string, unknown>
let at: string
const go = (hash: string, fromHeading: string, back = false) => {
  const old = `http://pc.example/${at}`
  if (!back) entries[hash] = null
  at = hash
  noteTitleOrigin(old, fromHeading)
}

beforeEach(() => {
  entries = { '#/library': null }
  at = '#/library'
  vi.stubGlobal('window', {
    location: { get hash() { return at }, get href() { return `http://pc.example/${at}` } },
    history: { get state() { return entries[at] }, replaceState: (s: unknown) => { entries[at] = s } },
  })
})
afterEach(() => vi.unstubAllGlobals())

describe('the page a title was opened from', () => {
  it('is the page outside the title, kept while moving between the title\'s own pages', () => {
    go('#/jobs', 'Library')
    expect(titleOrigin()).toBeNull()
    go('#/drama/3', 'Jobs')
    expect(titleOrigin()).toEqual({ href: '#/jobs', name: 'Jobs' })
    go('#/watch/3', 'Ep 3 · The Lantern')
    expect(titleOrigin()).toEqual({ href: '#/jobs', name: 'Jobs' })
    go('#/drama/4', 'Ep 3 · The Lantern')
    expect(titleOrigin()).toEqual({ href: '#/watch/3', name: 'Ep 3 · The Lantern' })
  })

  it('comes back with the history entry on a browser back, not from wherever the person was last', () => {
    go('#/series/7', 'Library')
    go('#/drama/3', 'Night Market Stories')
    go('#/library', 'Ep 3 · The Lantern')
    expect(titleOrigin()).toBeNull()
    go('#/drama/3', 'Library', true)
    expect(titleOrigin()).toEqual({ href: '#/series/7', name: 'Night Market Stories' })
  })

  it('is kept while moving between episodes of one series, so Back still goes to the series', () => {
    const series = { href: '#/series/8', name: 'Harbour Lights' }
    go('#/series/8', 'Library')
    go('#/drama/11', 'Harbour Lights')
    noteSeriesTitles([11, 12, 13])
    expect(titleOrigin()).toEqual(series)
    go('#/drama/12', 'Ep 1 · Low Tide')
    expect(titleOrigin()).toEqual(series)
    go('#/watch/12', 'Ep 2 · The Pier')
    go('#/drama/13', 'Ep 2 · The Pier')
    expect(titleOrigin()).toEqual(series)
    // A title outside the series still starts from the page it was opened from.
    go('#/drama/20', 'Ep 3 · Fog')
    expect(titleOrigin()).toEqual({ href: '#/drama/13', name: 'Ep 3 · Fog' })
  })
})
