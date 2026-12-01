import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { AddedViaIcon } from './AddedViaIcon'

const html = (via: string | null | undefined, withText = false) => renderToStaticMarkup(createElement(AddedViaIcon, { via, withText }))

describe('AddedViaIcon', () => {
  it.each([
    ['grab', 'Added with Grab'],
    ['browse', 'Added from Browse'],
    ['extension', 'Added with the extension'],
    ['manual_url', 'Added from a pasted link'],
  ])('%s gets a tooltip and a label that say so', (via, label) => {
    const out = html(via)
    expect(out).toContain(`title="${label}"`)
    expect(out).toContain(`aria-label="${label}"`)
  })

  it('shows nothing for a title made before the route was kept', () => {
    expect(html(null)).toBe('')
    expect(html('something-new')).toBe('')
  })

  it('can also write the words beside the icon', () => {
    expect(html('grab', true)).toContain('>Added with Grab</span>')
  })
})
