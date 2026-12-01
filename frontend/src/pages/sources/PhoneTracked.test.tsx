import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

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
    const html = renderToStaticMarkup(<PhoneTracked />)
    expect(html).toContain('Tracked on this phone')
    expect(html).toContain('Sample Owl')
    expect(html).toContain('Check for new chapters')
  })

  it('shows nothing outside the phone app', () => {
    vi.stubGlobal('window', { localStorage: { getItem: () => stored, setItem: vi.fn() } })
    expect(renderToStaticMarkup(<PhoneTracked />)).toBe('')
  })
})
