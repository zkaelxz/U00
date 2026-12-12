import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { PastedListing } from './PastedListing'

const render = (p: Partial<React.ComponentProps<typeof PastedListing>> = {}) =>
  renderToStaticMarkup(<PastedListing aiReady running={false} suggested={false} onExtract={() => {}} {...p} />)

describe('PastedListing', () => {
  it('stays closed unless the last run suggested it', () => {
    expect(render()).not.toMatch(/<details[^>]* open/)
    expect(render({ suggested: true })).toMatch(/<details[^>]* open/)
  })

  it('cannot extract from an empty box', () => {
    expect(render()).toMatch(/<button[^>]*disabled[^>]*>Extract from pasted text/)
  })

  it('says an AI engine is still needed when none is set', () => {
    expect(render({ aiReady: false })).toContain('Still needed: an AI engine')
    expect(render()).not.toContain('Still needed')
  })

  it('shows Extracting… while a run is going', () => {
    expect(render({ running: true })).toContain('Extracting…')
  })
})
