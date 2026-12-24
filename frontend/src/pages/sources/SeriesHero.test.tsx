import { renderToStaticMarkup } from 'react-dom/server'
import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { installFakeDom, type FakeElement } from '../../testDom'
import type { SourceSummary } from '../../types/sources'
import { SeriesHero } from './SeriesHero'

const src = (name: string, languages: string[]): SourceSummary => ({
  name, display_name: name, homepage: '', content_types: ['manhua'], languages,
  supports: { popular: false, latest: false, search: true, get_series: true, get_chapters: true, get_pages: true, download_page: false, get_chapter_text: false, get_audio_url: false, login: false },
  import_supported: true, auth_supported: false, supports_adult_toggle: false, enabled: true, adult_enabled: false, watermark_auto: true,
  health: 'green', has_saved_signin: false, pace: 'normal', fast_allowed: false, slowed_down: false, extension_only: false, needs_browser: false, filter_schema: {},
})
const CHAPTERS = [{ chapter_id: 'c1', title: 'Chapter 1' }, { chapter_id: 'c2', title: 'Chapter 2' }]

const show = (source: SourceSummary, readHere: boolean, track: { tracked?: boolean; canTrack?: boolean } = { canTrack: true }) =>
  renderToStaticMarkup(
    <SeriesHero
      open={{ source: source.name, series_id: 's1', title: 'Iron Lotus' }} title="Iron Lotus" siteUrl="https://x.example/s1"
      sourceInfo={source} chapters={CHAPTERS} readHere={readHere} {...track} onTracked={() => {}}
    />,
  )

describe('series top actions', () => {
  // The cover asks the window whether the phone app is around; these render on the server, where there is none.
  beforeEach(() => vi.stubGlobal('window', {}))
  afterEach(() => vi.unstubAllGlobals())

  it('on a wide screen, starts reading from the top and steps Track down to secondary', () => {
    const html = show(src('mangak', ['en']), true)
    expect(html).toContain('aria-label="Start reading"')
    expect(html).toContain('href="#/online/mangak/s1/c1"')
    expect(html.indexOf('Start reading')).toBeLessThan(html.indexOf('♡ Track'))
    expect(html).toMatch(/class="btn btn-secondary"[^>]*>♡ Track</)
  })

  it('leaves reading to the floating button elsewhere, with Track as the primary', () => {
    const html = show(src('mangak', ['en']), false)
    expect(html).not.toContain('Start reading')
    expect(html).toMatch(/class="btn btn-primary"[^>]*>♡ Track</)
  })

  it('on a site that hands over pages, Track asks first what should happen to new chapters', () => {
    expect(show(src('mangak', ['en']), false)).toMatch(/aria-haspopup="dialog"[^>]*>♡ Track</)
    const noPages = { ...src('mangak', ['en']), supports: { ...src('mangak', ['en']).supports, get_pages: false } }
    expect(show(noPages, false)).not.toContain('aria-haspopup')
  })

  it('offers no Track to a viewer who may not track, and the way to Tracked series once it is tracked', () => {
    expect(show(src('mangak', ['en']), false, { canTrack: false })).not.toContain('♡ Track')
    const done = show(src('mangak', ['en']), false, { tracked: true })
    expect(done).not.toContain('♡ Track')
    expect(done).toContain('In Tracked series: Open')
    expect(done).toContain('href="#/following"')
  })

  it('offers no Start on a site the app cannot read in place', () => {
    expect(show(src('other', ['en']), true)).not.toContain('Start reading')
  })

  it('says what the Library keeps under Add to Library, and nothing under Track', () => {
    const add = show(src('other', ['zh']), false)
    expect(add).toContain('♡ Add to Library')
    expect(add).toContain('Library keeps the pages and keeps names consistent across chapters.')
    expect(show(src('mangak', ['en']), false)).not.toContain('keeps the pages')
  })
})

describe('the floating Resume on a wide screen', () => {
  afterAll(() => vi.unstubAllGlobals())

  it('hears when the top Start scrolls out of view, so the floating button can come back', async () => {
    const { doc } = installFakeDom()
    let report: (entries: { isIntersecting: boolean }[]) => void = () => {}
    const watched: unknown[] = []
    vi.stubGlobal('IntersectionObserver', class {
      constructor(cb: typeof report) { report = cb }
      observe(el: unknown) { watched.push(el) }
      disconnect() {}
    })
    const { act, createElement } = await import('react')
    const { createRoot } = await import('react-dom/client')
    const seen: boolean[] = []
    const container = doc.body.appendChild(doc.createElement('div')) as FakeElement
    const root = createRoot(container as unknown as Element)
    await act(async () => root.render(createElement(SeriesHero, {
      open: { source: 'mangak', series_id: 's1', title: 'Iron Lotus' }, title: 'Iron Lotus', siteUrl: 'https://x.example/s1',
      sourceInfo: src('mangak', ['en']), chapters: CHAPTERS, readHere: true, onReadInView: (v: boolean) => seen.push(v),
    })))
    expect(watched).toHaveLength(1)
    await act(async () => report([{ isIntersecting: true }]))
    await act(async () => report([{ isIntersecting: false }]))
    expect(seen).toEqual([true, false])
    await act(async () => root.unmount())
  })
})
