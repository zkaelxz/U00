import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { ReadingCard } from './ReadingCard'

describe('ReadingCard', () => {
  it('offers the novel Show choice and the comic defaults without opening a book', () => {
    const html = renderToStaticMarkup(<ReadingCard />)
    for (const label of ['Show', 'Tap zones', 'Background', 'Show page number', 'Keep screen on', 'Low data', 'Manhua (Chinese) opens as', 'Manhwa (Korean) opens as', 'Manga (Japanese) opens as']) {
      expect(html).toContain(label)
    }
  })
})
