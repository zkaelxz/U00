import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { ExternalLink, SourceLink } from './ExternalLink'

describe('ExternalLink', () => {
  it('opens an http(s) address in a new tab without leaking the opener', () => {
    const html = renderToStaticMarkup(<ExternalLink href="https://example.com/a?b=1">Site</ExternalLink>)
    expect(html).toContain('href="https://example.com/a?b=1"')
    expect(html).toContain('target="_blank"')
    expect(html).toContain('rel="noopener noreferrer"')
  })

  it.each(['javascript:alert(1)', 'data:text/html,x', 'file:///etc/passwd', '', null, undefined])(
    'shows %s as plain text, never a link',
    (href) => {
      const html = renderToStaticMarkup(<ExternalLink href={href}>Label</ExternalLink>)
      expect(html).not.toContain('<a ')
      expect(html).toContain('Label')
    },
  )
})

describe('SourceLink', () => {
  it('renders nothing for an address that is not http(s)', () => {
    expect(renderToStaticMarkup(<SourceLink href="javascript:alert(1)" />)).toBe('')
    expect(renderToStaticMarkup(<SourceLink href={null} />)).toBe('')
  })

  it('links with the default text and class', () => {
    const html = renderToStaticMarkup(<SourceLink href="https://example.com/p" />)
    expect(html).toContain('Open original page')
    expect(html).toContain('class="source-link"')
    expect(html).toContain('rel="noopener noreferrer"')
  })
})
