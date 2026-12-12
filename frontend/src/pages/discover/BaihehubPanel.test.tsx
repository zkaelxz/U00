import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { BaihehubPanel } from './BaihehubPanel'

describe('BaihehubPanel', () => {
  it('mentions the English-to-Chinese step only when a translation engine is ready', () => {
    expect(renderToStaticMarkup(<BaihehubPanel engine="e" canTranslate />)).toContain('English is translated to Chinese first.')
    expect(renderToStaticMarkup(<BaihehubPanel engine="e" canTranslate={false} />)).not.toContain('translated to Chinese')
  })

  it('starts with Search disabled and no result block', () => {
    const html = renderToStaticMarkup(<BaihehubPanel engine="" canTranslate={false} />)
    expect(html).toMatch(/<button[^>]*disabled[^>]*>Search</)
    expect(html).not.toContain('baihehub-result')
  })
})
