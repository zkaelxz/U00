import { act } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { installFakeDom, propsOf, type FakeElement } from '../testDom'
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

  it('opens the series page for a place on a site whose chapters are not read in the app', () => {
    stubStorage(undefined, {
      'sources.lastRead.elsewhere/s1': { chapter: 'c2', page: 4, at: Date.now(), title: 'Salt Road', site: 'Elsewhere' },
      'sources.readList.elsewhere/s1': [{ id: 'c2', title: 'Ch. 2' }],
    })
    const html = renderToStaticMarkup(<OnlineHistoryPage />)
    expect(html).toContain('Elsewhere · Ch. 2, page 4')
    expect(html).toContain('href="#/sources?source=elsewhere&amp;series=s1&amp;title=Salt%20Road"')
    expect(html).toContain('aria-label="Open Salt Road"')
    expect(html).not.toContain('Continue')
  })

  it('hides what was read before the history was cleared', () => {
    stubStorage(undefined, { 'sources.lastRead.mangak/s1': { chapter: 'c2', page: 4, at: 5 }, 'readOnline.clearedAt': 10 })
    expect(renderToStaticMarkup(<OnlineHistoryPage />)).toContain('Nothing read yet')
  })

  it('lists a series first after reading it, and continues at the chapter reached', async () => {
    const { doc, win, stored } = installFakeDom()
    const chapters = [1, 2, 3].map((n) => ({ url: `https://a.example/s/owl/${n}`, title: `Ch. ${n}` }))
    const opened = (title: string, minutesAgo: number) => ({
      read: {}, last: chapters[0].url, lastAt: Date.now() - minutesAgo * 60_000,
      info: { title, cover: '', site: { name: 'Site', url: 'https://a.example/list', lang: 'en' }, chapter: chapters[0].url },
    })
    stored.set('baihe.pref.browse.phoneReads', JSON.stringify({
      'https://a.example/s/owl': opened('Owl Tales', 2), 'https://a.example/s/salt': opened('Salt Road', 1),
    }))
    const phone = Object.assign(win, {
      __baiheSaveKey: 'k',
      __baiheSeriesDone: (_id: string, _json: string) => {},
      BaiheShell: {
        fetchList: () => {},
        fetchSeries: (_key: string, id: string) => phone.__baiheSeriesDone(id, JSON.stringify({ title: 'Owl Tales', chapters })),
      },
    })
    const { createRoot } = await import('react-dom/client')
    const page = doc.body.appendChild(doc.createElement('div')) as FakeElement
    const root = createRoot(page as unknown as Element)
    const press = (label: string) => act(async () => {
      propsOf(page.find((e) => e.tagName === 'BUTTON' && (e.getAttribute('aria-label') ?? e.textContent) === label)).onClick()
    })
    const first = (tag: string) => page.find((e) => e.tagName === tag)?.textContent

    await act(async () => root.render(<OnlineHistoryPage />))
    expect(first('STRONG')).toBe('Salt Road')
    await press('Continue Owl Tales')
    expect(first('H2')).toBe('Ch. 1')
    await press('Next chapter')
    await press('Back to the chapters')
    await press('Back to the list')
    expect(first('STRONG')).toBe('Owl Tales')
    await press('Continue Owl Tales')
    expect(first('H2')).toBe('Ch. 2')
    await act(async () => root.unmount())
  })
})
