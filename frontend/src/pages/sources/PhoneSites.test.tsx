import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { PhoneSites } from './PhoneSites'

afterEach(() => { vi.unstubAllGlobals() })

describe('PhoneSites', () => {
  it('shows nothing outside the phone app', () => {
    vi.stubGlobal('window', {})
    expect(renderToStaticMarkup(<PhoneSites onOpen={() => {}} />)).toBe('')
  })

  it('offers adding a site in an app build that can read lists', () => {
    vi.stubGlobal('window', { BaiheShell: { fetchList: vi.fn() }, __baiheSaveKey: 'k' })
    const html = renderToStaticMarkup(<PhoneSites onOpen={() => {}} />)
    expect(html).toContain('Add a site')
    expect(html).toContain('On this phone')
  })

  it('lists series tracked on this phone with their cover and a way to check for new chapters', () => {
    const stored = JSON.stringify([{
      url: 'https://a.example/s/1', title: 'Sample Owl', cover: '', known: 3, lastRead: '',
      site: { name: 'Site', url: 'https://a.example/list', lang: 'en' },
    }])
    vi.stubGlobal('window', {
      BaiheShell: { fetchList: vi.fn() },
      __baiheSaveKey: 'k',
      localStorage: { getItem: (k: string) => (k === 'baihe.pref.browse.phoneTracked' ? stored : null), setItem: vi.fn() },
    })
    const html = renderToStaticMarkup(<PhoneSites onOpen={() => {}} />)
    expect(html).toContain('Tracked on this phone')
    expect(html).toContain('Sample Owl')
    expect(html).toContain('Check for new chapters')
  })
})
