import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { PhoneSeries } from './PhoneSeries'

afterEach(() => { vi.unstubAllGlobals() })

describe('PhoneSeries', () => {
  it('asks for an app update when the app cannot read series pages', () => {
    vi.stubGlobal('window', { BaiheShell: { fetchList: vi.fn() }, __baiheSaveKey: 'k' })
    expect(renderToStaticMarkup(<PhoneSeries url="https://a.example/s/1" name="Owl" onBack={() => {}} />)).toContain('Update the app')
  })

  it('shows the title and a loading line while the phone reads', () => {
    vi.stubGlobal('window', { BaiheShell: { fetchList: vi.fn(), fetchSeries: vi.fn() }, __baiheSaveKey: 'k' })
    const html = renderToStaticMarkup(<PhoneSeries url="https://a.example/s/1" name="Owl" onBack={() => {}} />)
    expect(html).toContain('Owl')
    expect(html).toContain('Loading the chapters')
  })
})
