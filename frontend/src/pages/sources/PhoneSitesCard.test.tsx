import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { PhoneSitesCard } from './PhoneSitesCard'

describe('PhoneSitesCard', () => {
  it('offers saving a site with a name, an address and a language', () => {
    const html = renderToStaticMarkup(<PhoneSitesCard />)
    expect(html).toContain('Phone sites')
    expect(html).toContain('Save site')
    expect(html).toContain('Address of its Popular list')
    expect(html).toContain('Address of its Latest list')
    expect(html).toContain('Export setup')
    // A button, not a label round a hidden input, so Tab reaches it.
    expect(html).toMatch(/<button type="button"[^>]*>Import setup…<\/button>/)
  })
})
