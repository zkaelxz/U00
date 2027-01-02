import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { SeriesPageData } from '../../api/series'
import { HiddenCard } from './SeriesPage'

const page = (over: Partial<SeriesPageData>): SeriesPageData => ({
  id: 3, name: 'Saga', is_private: false, owned_by_me: true, can_edit: true, has_instructions: false,
  glossary_term_count: 0, character_count: 0, speaker_mode: 'auto', titles: [], ...over,
})

describe('series hidden-from-Library switch', () => {
  it('shows the stored state and is editable for an editor', () => {
    const html = renderToStaticMarkup(<HiddenCard data={page({ hidden_from_library: true })} onSaved={() => {}} />)
    expect(html).toContain('Keep out of the main Library')
    expect(html).toMatch(/aria-checked="true"/)
    expect(html).not.toContain('disabled')
  })

  it('is read-only for a viewer', () => {
    const html = renderToStaticMarkup(<HiddenCard data={page({ can_edit: false })} onSaved={() => {}} />)
    expect(html).toContain('disabled')
  })
})
