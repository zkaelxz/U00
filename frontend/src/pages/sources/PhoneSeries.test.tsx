import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { listStep } from '../../phoneList'
import { PhoneSeries } from './PhoneSeries'

const SITE = { name: 'Site', url: 'https://a.example/list', lang: 'en' }
afterEach(() => { vi.unstubAllGlobals() })

describe('PhoneSeries', () => {
  it('asks for an app update when the app cannot read series pages', () => {
    vi.stubGlobal('window', { BaiheShell: { fetchList: vi.fn() }, __baiheSaveKey: 'k' })
    expect(renderToStaticMarkup(<PhoneSeries url="https://a.example/s/1" name="Owl" site={SITE} onBack={() => {}} />)).toContain('Update the app')
  })

  it('shows the title and a loading line while the phone reads', () => {
    vi.stubGlobal('window', { BaiheShell: { fetchList: vi.fn(), fetchSeries: vi.fn() }, __baiheSaveKey: 'k' })
    const html = renderToStaticMarkup(<PhoneSeries url="https://a.example/s/1" name="Owl" site={SITE} onBack={() => {}} />)
    expect(html).toContain('Owl')
    expect(html).toContain('Loading the chapters')
    expect(html).not.toContain('Move')
  })

  it('offers a way to another site for a tracked series before its own site has answered', () => {
    const tracked = JSON.stringify([{ url: 'https://a.example/s/1', title: 'Owl', cover: '', site: SITE, known: 3, lastRead: '' }])
    vi.stubGlobal('window', {
      BaiheShell: { fetchList: vi.fn(), fetchSeries: vi.fn() }, __baiheSaveKey: 'k',
      localStorage: { getItem: (k: string) => (k === 'baihe.pref.browse.phoneTracked' ? tracked : null), setItem: vi.fn() },
    })
    expect(renderToStaticMarkup(<PhoneSeries url="https://a.example/s/1" name="Owl" site={SITE} onBack={() => {}} />)).toContain('Move to another site…')
  })
})

describe('listStep', () => {
  it('reads the list direction from the chapter numbers', () => {
    expect(listStep([{ title: 'Ch. 1' }, { title: 'Ch. 9' }])).toBe(1)
    expect(listStep([{ title: 'Episode 47' }, { title: 'Episode 1' }])).toBe(-1)
    expect(listStep([{ title: 'Prologue' }, { title: 'Ch. 2' }])).toBe(0)
    expect(listStep([{ title: 'Ch. 1' }])).toBe(0)
    expect(listStep([{ title: 'Vol.1 Ch.10' }, { title: 'Vol.1 Ch.1' }])).toBe(-1)
    expect(listStep([{ title: 'Vol.1 Ch.9' }, { title: 'Vol.2 Ch.1' }])).toBe(1)
    expect(listStep([{ title: 'Ch. 2' }, { title: 'Ch. 1' }, { title: 'Prologue' }])).toBe(-1)
    expect(listStep([{ title: 'Prologue' }, { title: 'Epilogue' }])).toBe(0)
  })
})
