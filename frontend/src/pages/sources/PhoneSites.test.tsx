import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { titleMatches } from '../../phoneList'
import { PhoneSites } from './PhoneSites'

afterEach(() => { vi.unstubAllGlobals() })

describe('PhoneSites', () => {
  it('shows nothing outside the phone app', () => {
    vi.stubGlobal('window', {})
    expect(renderToStaticMarkup(<PhoneSites onOpen={() => {}} />)).toBe('')
  })

  it('lists the phone sites without an add form or a separate heading', () => {
    vi.stubGlobal('window', {
      BaiheShell: { fetchList: vi.fn() },
      __baiheSaveKey: 'k',
      localStorage: { getItem: (k: string) => (k === 'baihe.pref.browse.phoneSites' ? JSON.stringify([{ name: 'Example Reader', url: 'https://a.example/list', lang: 'en' }]) : null), setItem: vi.fn() },
    })
    const html = renderToStaticMarkup(<PhoneSites onOpen={() => {}} />)
    expect(html).toContain('Example Reader')
    expect(html).toContain('English')
    expect(html).not.toContain('Add a site')
    expect(html).not.toContain('On this phone')
  })

  it('filters titles by every word typed, in any case', () => {
    expect(titleMatches('The Night Owl Café', 'owl NIGHT')).toBe(true)
    expect(titleMatches('The Night Owl Café', 'owl moon')).toBe(false)
    expect(titleMatches('Anything', '  ')).toBe(true)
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
