import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { DEFAULT_VIEW } from '../following/followView'
import { PhoneTracked } from './PhoneTracked'

afterEach(() => { vi.unstubAllGlobals() })

const stored = JSON.stringify([{
  url: 'https://a.example/s/1', title: 'Sample Owl', cover: '', known: 3, lastRead: '',
  site: { name: 'Site', url: 'https://a.example/list', lang: 'en' },
}])
const phone = (extra: Record<string, unknown> = {}) => ({
  BaiheShell: { fetchList: vi.fn() },
  __baiheSaveKey: 'k',
  localStorage: { getItem: (k: string) => (k === 'baihe.pref.browse.phoneTracked' ? stored : null), setItem: vi.fn() },
  ...extra,
})

describe('PhoneTracked', () => {
  it('lists series tracked on this phone with a way to check for new chapters', () => {
    vi.stubGlobal('window', phone())
    const html = renderToStaticMarkup(<PhoneTracked view={DEFAULT_VIEW} query="" />)
    expect(html).toContain('Tracked on this phone')
    expect(html).toContain('Sample Owl')
    expect(html).toContain('Check for new chapters')
  })

  it('leaves out series the search does not match and keeps the rest of the list in view', () => {
    vi.stubGlobal('window', phone())
    expect(renderToStaticMarkup(<PhoneTracked view={DEFAULT_VIEW} query="zzz" />)).not.toContain('Sample Owl')
    expect(renderToStaticMarkup(<PhoneTracked view={{ ...DEFAULT_VIEW, onlyStarted: true }} query="" />)).not.toContain('Sample Owl')
  })

  it('shows the chapters not yet read as unread, and a Continue button', () => {
    const reads = JSON.stringify({ 'https://a.example/s/1': { read: { x: 1 }, last: 'x', lastAt: 5 } })
    vi.stubGlobal('window', phone({ localStorage: { getItem: (k: string) => (k === 'baihe.pref.browse.phoneTracked' ? stored : k === 'baihe.pref.browse.phoneReads' ? reads : null), setItem: vi.fn() } }))
    const html = renderToStaticMarkup(<PhoneTracked view={DEFAULT_VIEW} query="" />)
    expect(html).toContain('aria-label="2 new chapters"')
    expect(html).toContain('Continue Sample Owl')
    expect(renderToStaticMarkup(<PhoneTracked view={{ ...DEFAULT_VIEW, showContinue: false }} query="" />)).not.toContain('Continue Sample Owl')
  })

  it('shows nothing outside the phone app', () => {
    vi.stubGlobal('window', { localStorage: { getItem: () => stored, setItem: vi.fn() } })
    expect(renderToStaticMarkup(<PhoneTracked view={DEFAULT_VIEW} query="" />)).toBe('')
  })
})
