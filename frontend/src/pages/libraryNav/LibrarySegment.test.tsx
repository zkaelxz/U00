import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { LibrarySegment } from './LibrarySegment'
import { OnlineSegment } from './OnlineSegment'

const loaded = vi.hoisted(() => ({ series: [] as unknown[] }))
vi.mock('../../hooks/useLoad', () => ({ useLoad: () => ({ data: { items: loaded.series }, error: null }) }))

const labels = (html: string) => [...html.matchAll(/<a [^>]*>([^<]*)<\/a>/g)].map((m) => m[1])

describe('LibrarySegment', () => {
  it('offers Series only once there is a series', () => {
    loaded.series = []
    expect(labels(renderToStaticMarkup(<LibrarySegment current="library" />))).toEqual(['Library', 'History'])
    loaded.series = [{ id: 1 }]
    expect(labels(renderToStaticMarkup(<LibrarySegment current="library" />))).toEqual(['Library', 'Series', 'History'])
  })

  it('marks the Series page as current, even before the list has answered', () => {
    loaded.series = []
    const html = renderToStaticMarkup(<LibrarySegment current="series" />)
    expect(html.match(/aria-current="page"/g)).toHaveLength(1)
    expect(html).toMatch(/<a [^>]*href="#\/series"[^>]*aria-current="page"[^>]*>Series<\/a>/)
  })
})

describe('OnlineSegment', () => {
  it('lists Updates between the tracked series and what was read last', () => {
    const html = renderToStaticMarkup(<OnlineSegment current="updates" />)
    expect(labels(html)).toEqual(['Browse', 'Tracked series', 'Updates', 'Recently read'])
    expect(html).toMatch(/<a [^>]*aria-current="page"[^>]*>Updates<\/a>/)
  })
})
