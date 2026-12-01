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
})
