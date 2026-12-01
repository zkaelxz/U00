import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { PhoneReader } from './PhoneReader'

afterEach(() => { vi.unstubAllGlobals() })

describe('PhoneReader', () => {
  it('asks for an app update when the app cannot find chapter pictures', () => {
    vi.stubGlobal('window', { BaiheShell: { fetchList: vi.fn() }, __baiheSaveKey: 'k' })
    expect(renderToStaticMarkup(<PhoneReader url="https://a.example/r/1" title="Ch. 1" onBack={() => {}} />)).toContain('Update the app')
  })

  it('shows the title and a waiting line while the phone looks', () => {
    vi.stubGlobal('window', { BaiheShell: { fetchList: vi.fn(), fetchChapter: vi.fn() }, __baiheSaveKey: 'k' })
    const html = renderToStaticMarkup(<PhoneReader url="https://a.example/r/1" title="Ch. 1" onBack={() => {}} onNext={() => {}} />)
    expect(html).toContain('Ch. 1')
    expect(html).toContain('Finding the pictures')
    expect(html).toContain('Next chapter')
    expect(html).not.toContain('Previous chapter')
  })
})
