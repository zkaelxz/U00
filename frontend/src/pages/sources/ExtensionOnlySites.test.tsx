import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { ExtensionSite } from '../../types/sources'
import { ExtensionOnlySites } from './ExtensionOnlySites'

const sites = [
  { name: 'Alpha', host: 'alpha.example.test', extension_only: true, rotating: false },
  { name: 'Beta', host: 'beta12.example.test', extension_only: true, rotating: true },
] as ExtensionSite[]

describe('ExtensionOnlySites', () => {
  it('links each address to its site in a new tab and offers a copy button', () => {
    const html = renderToStaticMarkup(<ExtensionOnlySites sites={sites} onSettings={() => undefined} />)
    expect(html).toContain('href="https://alpha.example.test/"')
    expect(html).toContain('target="_blank"')
    expect(html).toContain('rel="noopener noreferrer"')
    expect(html).toContain('Copy link to Alpha')
  })

  it('offers an address change only for the rotating site, and only on the PC', () => {
    const pc = renderToStaticMarkup(<ExtensionOnlySites sites={sites} onSettings={() => undefined} />)
    expect(pc.match(/Change address/g)).toHaveLength(1)
    expect(renderToStaticMarkup(<ExtensionOnlySites sites={sites} />)).not.toContain('Change address')
  })
})
