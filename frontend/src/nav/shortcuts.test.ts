import { describe, expect, it } from 'vitest'

import { globalShortcut } from './palette'

describe('globalShortcut', () => {
  it('"/" goes to the page search box on the pages that have one, else to quick search', () => {
    for (const name of ['library', 'settings', 'sources', 'discover', 'jobs', 'history', 'help', 'make-subtitles'] as const) {
      expect(globalShortcut('/', { name })).toBe('search')
    }
    expect(globalShortcut('/', { name: 'translate' })).toBe('palette')
  })

  it('"?" opens the list on every page but Review, which has its own', () => {
    expect(globalShortcut('?', { name: 'library' })).toBe('sheet')
    expect(globalShortcut('?', { name: 'jobs' })).toBe('sheet')
    expect(globalShortcut('?', { name: 'drama', id: 1, stage: 'review' })).toBeNull()
    expect(globalShortcut('/', { name: 'drama', id: 1, stage: 'review' })).toBeNull()
    expect(globalShortcut('?', { name: 'drama', id: 1, stage: null })).toBeNull()
    expect(globalShortcut('?', { name: 'drama', id: 1, stage: 'translate' })).toBe('sheet')
    expect(globalShortcut('/', { name: 'drama', id: 1, stage: 'translate' })).toBe('palette')
  })

  it('ignores other keys', () => {
    expect(globalShortcut('j', { name: 'library' })).toBeNull()
  })
})
