import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { LibrarySegment } from './LibrarySegment'

vi.mock('../../hooks/useFeatures', () => ({ useFeatures: () => ({}) }))

describe('LibrarySegment', () => {
  it('renders Library, Updates and History without a width check, since the sidebar no longer lists the last two', () => {
    const html = renderToStaticMarkup(<LibrarySegment current="updates" />)
    const labels = [...html.matchAll(/<a [^>]*>([^<]*)<\/a>/g)].map((m) => m[1])
    expect(labels).toEqual(['Library', 'Updates', 'History'])
    expect(html.match(/aria-current="page"/g)).toHaveLength(1)
    expect(html).toMatch(/<a [^>]*aria-current="page"[^>]*>Updates<\/a>/)
  })
})
