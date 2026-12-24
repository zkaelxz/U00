import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { DisabledReason } from './DisabledReason'

describe('DisabledReason', () => {
  it('shows the reason as visible text a button can point at', () => {
    const html = renderToStaticMarkup(<DisabledReason id="r">a voice.</DisabledReason>)
    expect(html).toContain('id="r"')
    expect(html).toContain('a voice.')
  })

  it('says what is still needed, with a way to get it', () => {
    const html = renderToStaticMarkup(<DisabledReason id="r" fix={{ label: 'Set an engine', href: '#/settings' }}>an engine.</DisabledReason>)
    expect(html).toContain('Still needed: an engine.')
    expect(html).toContain('<a href="#/settings">Set an engine</a>')
    expect(renderToStaticMarkup(<DisabledReason id="r" fix={{ label: 'Choose a file', onClick: () => {} }}>a file.</DisabledReason>)).toContain('<button type="button" class="link">Choose a file</button>')
  })

  it('renders nothing once the button is no longer disabled for it', () => {
    expect(renderToStaticMarkup(<DisabledReason id="r">{null}</DisabledReason>)).toBe('')
  })
})
