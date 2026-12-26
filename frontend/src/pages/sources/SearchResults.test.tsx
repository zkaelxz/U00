import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { DramaSummary } from '../../api/types'
import type { SearchResult, SourceSummary } from '../../types/sources'
import { SearchResults } from './SearchPanel'

const src = (name: string, display: string, over: Partial<SourceSummary> = {}): SourceSummary => ({
  name, display_name: display, homepage: '', content_types: [], languages: ['en'],
  supports: { popular: false, latest: false, search: true, get_series: true, get_chapters: true, get_pages: true, download_page: false, get_chapter_text: false, get_audio_url: false, login: false },
  import_supported: true, auth_supported: false, supports_adult_toggle: false, enabled: true, adult_enabled: false, watermark_auto: true,
  health: 'green', has_saved_signin: false, pace: 'normal', fast_allowed: false, slowed_down: false, extension_only: false, failing_stages: [], needs_browser: false, filter_schema: {}, ...over,
})
const SOURCES = [src('a', 'Site A'), src('b', 'Site B', { languages: ['ko'], health: 'yellow' })]

const drama = (over: Partial<DramaSummary> = {}) => ({
  id: 7, title_zh: '莲灯', title_en: 'Lotus Lantern', media_type: 'manhua', read_percent: 20, has_cover_art: false, ...over,
}) as DramaSummary

const sites: SearchResult = {
  kind: 'search', query: 'lotus', cancelled: false, errors: {}, per_source_counts: {},
  results: [{
    title: 'Iron Lotus', key: 'iron', sources: ['a', 'b'],
    entries: [
      { source: 'a', series_id: 'i1', title: 'Iron Lotus', url: 'https://a.example/i1', cover_url: '' },
      { source: 'b', series_id: 'i2', title: 'Iron Lotus', url: 'https://b.example/i2', cover_url: '' },
    ],
  }],
}

const show = (result: SearchResult | null, library: DramaSummary[] | null, { more = 0, running = false } = {}) =>
  renderToStaticMarkup(
    <SearchResults
      result={result} library={library ? { query: 'lotus', items: library, more } : null} running={running} sources={SOURCES} remote={false} hidden={false}
      shown={30} onShowMore={() => {}} onClear={() => {}} onRetry={() => {}} onOpen={() => {}} onUseLink={null}
    />,
  )

describe('search results', () => {
  it('lists Library matches first, then one row per site', () => {
    const html = show(sites, [drama()])
    expect(html).toContain('Results for &quot;lotus&quot;')
    const lib = html.indexOf('In your Library')
    const onSites = html.indexOf('On sites')
    expect(lib).toBeGreaterThan(-1)
    expect(onSites).toBeGreaterThan(lib)
    expect(html.indexOf('Lotus Lantern')).toBeLessThan(onSites)
    expect(html).toContain('Manhua · 20% read')
    expect(html).toContain('href="#/drama/7"')
    // The title found on two sites is two rows, each with its own Open.
    expect(html).toContain('aria-label="Open on Site A"')
    expect(html).toContain('aria-label="Open on Site B"')
    expect(html.indexOf('aria-label="Open on Site A"')).toBeGreaterThan(onSites)
  })

  it('gives each site row its language and one status phrase, and no add button', () => {
    const html = show(sites, null)
    expect(html).toContain('Site A · English')
    expect(html).toContain('Site B · Korean')
    expect(html).toContain('works well')
    expect(html).toContain('slow right now')
    expect(html).not.toContain('Add to Library')
    expect(html).not.toContain('>Track<')
    // No Library group, so no group labels either.
    expect(html).not.toContain('In your Library')
    expect(html).not.toContain('On sites')
  })

  it('shows Library matches while the sites are still being searched, with no Clear until they finish', () => {
    const html = show(null, [drama({ title_en: null })], { running: true })
    expect(html).toContain('莲灯')
    expect(html).toContain('Results for &quot;lotus&quot;')
    // Clear can't stop the running search, whose results would come back after it.
    expect(html).not.toContain('>Clear<')
    expect(show(sites, [drama()])).toContain('>Clear<')
  })

  it('says how many more Library titles matched, with a way to the Library', () => {
    const html = show(null, [drama()], { more: 15 })
    expect(html).toContain('15 more in your Library.')
    expect(html).toContain('href="#/library"')
    expect(show(null, [drama()])).not.toContain('more in your Library')
  })

  it('says the sites had nothing when only the Library matched', () => {
    const html = show({ ...sites, results: [] }, [drama()])
    expect(html).toContain('Nothing on the sites.')
    expect(html).not.toContain('No results for')
  })

  it('shows nothing before any search', () => {
    expect(show(null, null)).toBe('')
    expect(show(null, [])).toBe('')
  })
})
