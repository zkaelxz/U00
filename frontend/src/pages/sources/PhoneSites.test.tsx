import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { phoneLists, titleMatches } from '../../phoneList'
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

  it('gives a site a tab for each list it has, and an older single address is its Popular list', () => {
    const base = { name: 'Site A', url: 'https://a.example/top', lang: 'en' }
    expect(phoneLists(base)).toEqual([['Popular', 'https://a.example/top']])
    expect(phoneLists({ ...base, popular_url: 'https://a.example/top', latest_url: 'https://a.example/new' }).map(([l]) => l)).toEqual(['Popular', 'Latest'])
    expect(phoneLists({ ...base, url: 'https://a.example/new', popular_url: '', latest_url: 'https://a.example/new' })).toEqual([['Latest', 'https://a.example/new']])
  })
})
