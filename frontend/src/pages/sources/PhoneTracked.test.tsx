import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { applyView, DEFAULT_VIEW, type FollowView } from '../following/followView'
import { PhoneTracked } from './PhoneTracked'
import { usePhoneRows } from './usePhoneRows'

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

function Group({ view, query }: { view: FollowView; query: string }) {
  const phone = usePhoneRows()
  return <PhoneTracked phone={phone} shown={applyView(phone.rows, view, query)} view={view} query={query} optionsFor={null} onOptions={() => {}} onUntracked={() => {}} />
}

describe('PhoneTracked', () => {
  it('lists series tracked on this phone with a way to check for new chapters', () => {
    vi.stubGlobal('window', phone())
    const html = renderToStaticMarkup(<Group view={DEFAULT_VIEW} query="" />)
    expect(html).toContain('On this phone only')
    expect(html).toContain('Sample Owl')
    expect(html).toContain('Check for new chapters')
  })

  it('leaves out series the search or the filter does not match, and the group with them', () => {
    vi.stubGlobal('window', phone())
    expect(renderToStaticMarkup(<Group view={DEFAULT_VIEW} query="zzz" />)).not.toContain('On this phone only')
    expect(renderToStaticMarkup(<Group view={{ ...DEFAULT_VIEW, onlyStarted: true }} query="" />)).not.toContain('On this phone only')
  })

  it('shows the chapters not yet read as unread, and a Continue button', () => {
    const reads = JSON.stringify({ 'https://a.example/s/1': { read: { x: 1 }, last: 'x', lastAt: 5 } })
    vi.stubGlobal('window', phone({ localStorage: { getItem: (k: string) => (k === 'baihe.pref.browse.phoneTracked' ? stored : k === 'baihe.pref.browse.phoneReads' ? reads : null), setItem: vi.fn() } }))
    const html = renderToStaticMarkup(<Group view={DEFAULT_VIEW} query="" />)
    expect(html).toContain('aria-label="2 new chapters"')
    expect(html).toContain('Continue Sample Owl')
    expect(renderToStaticMarkup(<Group view={{ ...DEFAULT_VIEW, showContinue: false }} query="" />)).not.toContain('Continue Sample Owl')
  })

  it('shows nothing outside the phone app', () => {
    vi.stubGlobal('window', { localStorage: { getItem: () => stored, setItem: vi.fn() } })
    expect(renderToStaticMarkup(<Group view={DEFAULT_VIEW} query="" />)).not.toContain('Sample Owl')
  })
})
