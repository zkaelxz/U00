import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { DramaDetail } from '../../api/types'
import { TitleActionRows } from './TitleMoreMenu'

beforeEach(() => {
  const localStorage = { getItem: () => null, setItem() {}, removeItem() {} }
  vi.stubGlobal('window', { name: '', location: { hash: '#/drama/3' }, localStorage, matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }) })
})
afterEach(() => vi.unstubAllGlobals())

const rows = (over: Partial<DramaDetail>) =>
  renderToStaticMarkup(<TitleActionRows id={3} drama={{ id: 3, media_type: null, source_url: null, ...over } as unknown as DramaDetail} />)

describe('TitleActionRows Watch and Listen', () => {
  it('offers Watch for a title with a video, even with no media type', () => {
    const html = rows({ original_media: 'video' })
    expect(html).toContain('href="#/watch/3"')
    expect(html).toContain('>Watch<')
  })
  it('offers Listen for sound only, and nothing extra for a title with nothing to play', () => {
    expect(rows({ original_media: 'audio' })).toContain('>Listen<')
    expect(rows({ original_media: null })).not.toContain('#/watch/3')
  })
  it('keeps novels and comics on Read', () => {
    expect(rows({ media_type: 'novel', original_media: 'audio' })).not.toContain('#/watch/3')
  })
})
