import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import OnlineHistoryPage from './OnlineHistory'

afterEach(() => { vi.unstubAllGlobals() })

function stubStorage(value?: string) {
  const data = new Map<string, string>(value ? [['baihe.pref.browse.phoneReads', value]] : [])
  vi.stubGlobal('window', { localStorage: { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => { data.set(k, v) } } })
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
})
