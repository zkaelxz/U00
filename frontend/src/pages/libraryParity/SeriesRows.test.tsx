import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { SeriesRows } from './SeriesRows'

const row = (id: number, titles: number) => ({
  id, name: `Series ${id}`, character_count: 2, glossary_term_count: 1,
  dramas: Array.from({ length: titles }, (_, i) => ({ id: id * 100 + i, status: i === 0 ? 'translated' : null })),
})

describe('SeriesRows', () => {
  it('lists series with several titles first and only five rows until expanded', () => {
    const items = [row(1, 1), row(2, 3), row(3, 1), row(4, 2), row(5, 1), row(6, 1), row(7, 4)]
    const html = renderToStaticMarkup(<SeriesRows items={items} sharing={() => null} />)
    const names = [...html.matchAll(/<strong>(Series \d)<\/strong>/g)].map((m) => m[1])
    expect(names).toEqual(['Series 2', 'Series 4', 'Series 7', 'Series 1', 'Series 3'])
    expect(html).toContain('Show all 7 series')
    expect(html).not.toContain('>Open<')
  })

  it('links each row to its series page and counts titles and translated ones', () => {
    const html = renderToStaticMarkup(<SeriesRows items={[row(9, 3)]} sharing={() => null} />)
    expect(html).toContain('href="#/series/9"')
    expect(html).toContain('3 titles · 1 translated · 2 shared characters · 1 glossary term')
  })

  it('leaves out zero counts', () => {
    const quiet = { id: 3, name: 'Quiet', character_count: 0, glossary_term_count: 0, dramas: [{ id: 1, status: null }] }
    const html = renderToStaticMarkup(<SeriesRows items={[quiet]} sharing={() => null} />)
    expect(html).toContain('>1 title<')
  })

  it('badges a series hidden from the Library next to its name', () => {
    const html = renderToStaticMarkup(<SeriesRows items={[{ ...row(4, 2), hidden_from_library: true }, row(5, 2)]} sharing={() => null} />)
    expect(html.match(/Hidden from Library/g)).toHaveLength(1)
  })
})
