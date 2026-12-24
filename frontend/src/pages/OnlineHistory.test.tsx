import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import OnlineHistoryPage from './OnlineHistory'

afterEach(() => { vi.unstubAllGlobals() })

function stubStorage(value?: string, extra: Record<string, unknown> = {}) {
  const data = new Map<string, string>(value ? [['baihe.pref.browse.phoneReads', value]] : [])
  for (const [k, v] of Object.entries(extra)) data.set(`baihe.pref.${k}`, JSON.stringify(v))
  vi.stubGlobal('window', { localStorage: { get length() { return data.size }, key: (i: number) => [...data.keys()][i] ?? null, getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => { data.set(k, v) } } })
}

describe('OnlineHistoryPage', () => {
  it('says so when nothing was read', () => {
    stubStorage()
    expect(renderToStaticMarkup(<OnlineHistoryPage />)).toContain('Nothing read yet')
  })

  it('lists a series opened on this phone with a continue button', () => {
    const info = { title: 'Owl Tales', cover: '', site: { name: 'Site', url: 'https://a.example/list', lang: 'en' }, chapter: 'c2' }
    stubStorage(JSON.stringify({ 'https://a.example/s/1': { read: {}, last: 'c2', lastAt: Date.now(), info } }))
    const html = renderToStaticMarkup(<OnlineHistoryPage />)
    expect(html).toContain('Owl Tales')
    expect(html).toContain('Continue Owl Tales')
  })

  it('lists a chapter read in the web reader, linking back to its page', () => {
    stubStorage(undefined, { 'sources.lastRead.mangak/s1': { chapter: 'c2', page: 4, at: Date.now(), title: 'Salt Road', site: 'MangaK' } })
    const html = renderToStaticMarkup(<OnlineHistoryPage />)
    expect(html).toContain('Salt Road')
    expect(html).toContain('href="#/online/mangak/s1/c2?page=4"')
    expect(html).toContain('Clear history')
  })

  it('hides what was read before the history was cleared', () => {
    stubStorage(undefined, { 'sources.lastRead.mangak/s1': { chapter: 'c2', page: 4, at: 5 }, 'readOnline.clearedAt': 10 })
    expect(renderToStaticMarkup(<OnlineHistoryPage />)).toContain('Nothing read yet')
  })
})
