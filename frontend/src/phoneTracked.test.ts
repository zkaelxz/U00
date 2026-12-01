import { describe, expect, it } from 'vitest'

import { chapterCount, isTracked, newChapters, track, untrack, update, type TrackedPhoneSeries } from './phoneTracked'

const entry = (url: string, known = 10): TrackedPhoneSeries => ({
  url, title: 'Sample', cover: '', site: { name: 'Site', url: 'https://a.example/list', lang: 'en' }, known, lastRead: '',
})

describe('phone tracked list', () => {
  it('adds a series once and removes it', () => {
    const one = track([], entry('https://a.example/s/1'))
    expect(track(one, entry('https://a.example/s/1'))).toBe(one)
    expect(isTracked(one, 'https://a.example/s/1')).toBe(true)
    expect(untrack(one, 'https://a.example/s/1')).toEqual([])
  })

  it('changes only the entry asked for', () => {
    const list = [entry('https://a.example/s/1'), entry('https://a.example/s/2')]
    const next = update(list, 'https://a.example/s/2', { known: 12, lastRead: 'https://a.example/r/5' })
    expect(next[0]).toBe(list[0])
    expect(next[1]).toMatchObject({ known: 12, lastRead: 'https://a.example/r/5' })
  })

  it('counts new chapters from the total when the list is paged', () => {
    expect(chapterCount({ total: 49, chapters: new Array(20).fill({ url: '', title: '', badge: '' }) })).toBe(49)
    expect(chapterCount({ total: 0, chapters: new Array(3).fill({ url: '', title: '', badge: '' }) })).toBe(3)
    expect(newChapters(entry('u', 10), 13)).toBe(3)
    expect(newChapters(entry('u', 10), 8)).toBe(0)
  })
})
