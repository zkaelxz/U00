import { afterEach, describe, expect, it, vi } from 'vitest'

import { canFetchChapter, canFetchList, canFetchSeries, fetchPhoneChapter, fetchPhoneList, fetchPhoneSeries, phonePagePath } from './phoneList'

afterEach(() => { vi.unstubAllGlobals() })

describe('phone list call', () => {
  it('is unavailable in a browser or without the page key', () => {
    vi.stubGlobal('window', {})
    expect(canFetchList()).toBe(false)
    vi.stubGlobal('window', { BaiheShell: { fetchList: vi.fn() } })
    expect(canFetchList()).toBe(false)
  })

  it('sends the key, an id and the address, and returns the cards that answer', async () => {
    const win: Record<string, unknown> = { __baiheSaveKey: 'k' }
    win.BaiheShell = {
      fetchList: (key: string, id: string, url: string) => {
        expect(key).toBe('k')
        expect(url).toBe('https://a.example/list')
        queueMicrotask(() => (win.__baiheListDone as (i: string, j: string) => void)(id, JSON.stringify({
          shape: 'series',
          cards: [{ url: 'https://a.example/s/1', title: 'One', cover: '', badge: '12 ch' }, { title: 'no address' }],
        })))
      },
    }
    vi.stubGlobal('window', win)
    const page = await fetchPhoneList('https://a.example/list')
    expect(page.shape).toBe('series')
    expect(page.cards).toEqual([{ url: 'https://a.example/s/1', title: 'One', cover: '', badge: '12 ch' }])
  })

  it('answers empty when the app throws or sends junk', async () => {
    const win: Record<string, unknown> = { __baiheSaveKey: 'k' }
    win.BaiheShell = { fetchList: (_k: string, id: string) => queueMicrotask(() => (win.__baiheListDone as (i: string, j: string) => void)(id, 'junk')) }
    vi.stubGlobal('window', win)
    expect((await fetchPhoneList('https://a.example/x')).cards).toEqual([])
    win.BaiheShell = { fetchList: () => { throw new Error('gone') } }
    expect((await fetchPhoneList('https://a.example/x')).cards).toEqual([])
  })
})

describe('phone series call', () => {
  it('needs an app build that has the series call', () => {
    vi.stubGlobal('window', { BaiheShell: { fetchList: vi.fn() }, __baiheSaveKey: 'k' })
    expect(canFetchSeries()).toBe(false)
  })

  it('returns the title and the chapters that answer, in order', async () => {
    const win: Record<string, unknown> = { __baiheSaveKey: 'k' }
    win.BaiheShell = {
      fetchList: vi.fn(),
      fetchSeries: (key: string, id: string, url: string) => {
        expect(key).toBe('k')
        expect(url).toBe('https://a.example/s/owl')
        queueMicrotask(() => (win.__baiheSeriesDone as (i: string, j: string) => void)(id, JSON.stringify({
          title: 'Owl', cover: 'https://a.example/c.png', summary: '', total: 3,
          chapters: [{ url: 'https://a.example/s/owl/2', title: 'Ch. 2', badge: '1 day ago' }, { title: 'no address' }],
        })))
      },
    }
    vi.stubGlobal('window', win)
    const series = await fetchPhoneSeries('https://a.example/s/owl')
    expect(series.title).toBe('Owl')
    expect(series.total).toBe(3)
    expect(series.chapters).toEqual([{ url: 'https://a.example/s/owl/2', title: 'Ch. 2', badge: '1 day ago' }])
  })

  it('answers empty on junk', async () => {
    const win: Record<string, unknown> = { __baiheSaveKey: 'k' }
    win.BaiheShell = { fetchList: vi.fn(), fetchSeries: (_k: string, id: string) => queueMicrotask(() => (win.__baiheSeriesDone as (i: string, j: string) => void)(id, 'junk')) }
    vi.stubGlobal('window', win)
    expect((await fetchPhoneSeries('https://a.example/x')).chapters).toEqual([])
  })
})

describe('phone chapter call', () => {
  it('needs an app build that has the chapter call', () => {
    vi.stubGlobal('window', { BaiheShell: { fetchList: vi.fn(), fetchSeries: vi.fn() }, __baiheSaveKey: 'k' })
    expect(canFetchChapter()).toBe(false)
  })

  it('returns how many pictures were found, under the id the app answered', async () => {
    const win: Record<string, unknown> = { __baiheSaveKey: 'k' }
    win.BaiheShell = {
      fetchList: vi.fn(),
      fetchChapter: (key: string, id: string, url: string) => {
        expect(key).toBe('k')
        expect(url).toBe('https://a.example/r/1')
        queueMicrotask(() => (win.__baiheChapterDone as (i: string, j: string) => void)(id, JSON.stringify({ count: 7, complete: true })))
      },
    }
    vi.stubGlobal('window', win)
    const pages = await fetchPhoneChapter('https://a.example/r/1')
    expect(pages.count).toBe(7)
    expect(pages.complete).toBe(true)
    expect(phonePagePath(pages.id, 2)).toBe(`/phone-page/${pages.id}/2`)
  })

  it('answers no pictures when the app throws or sends junk', async () => {
    const win: Record<string, unknown> = { __baiheSaveKey: 'k' }
    win.BaiheShell = { fetchList: vi.fn(), fetchChapter: (_k: string, id: string) => queueMicrotask(() => (win.__baiheChapterDone as (i: string, j: string) => void)(id, 'junk')) }
    vi.stubGlobal('window', win)
    expect((await fetchPhoneChapter('https://a.example/r/1')).count).toBe(0)
    win.BaiheShell = { fetchList: vi.fn(), fetchChapter: () => { throw new Error('gone') } }
    expect((await fetchPhoneChapter('https://a.example/r/1')).count).toBe(0)
  })
})
