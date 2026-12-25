import { renderToStaticMarkup } from 'react-dom/server'
import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest'

import type { SeriesResult, SourceSummary, TrackedSeries } from '../../types/sources'
import { SeriesPanel } from './SeriesPanel'
import type { SeriesView } from './sourcesSeries'
import type { SourcesJob } from './useSourcesJob'

const tracked: TrackedSeries = {
  source: 'old', series_id: 'o1', title: 'Owl Tales', url: '', drama_id: null, last_checked: 1, next_check_at: null, last_check_error: null,
  save_cbz: false, failing_saves: [], auto_import: null, extension_only: false, site_trouble: null, silent_since: null,
}
const refused = { status: 503, code: 'dependency_unavailable', message: 'x', details: { reason: 'UNAVAILABLE' } }

const show = (view: Partial<SeriesView>, { startError = null as unknown, row = tracked as TrackedSeries | null } = {}) =>
  renderToStaticMarkup(
    <SeriesPanel
      open={{ source: 'old', series_id: 'o1', title: 'Owl Tales' }} display="Old Site" job={{ startError } as SourcesJob<SeriesResult>}
      view={{ status: 'idle', result: null, error: null, busyOther: false, ...view } as SeriesView} tracked={row} remote={false}
      cleared={false} busyEnded={false} focusKey={0} showBack={false} onReload={() => {}} onClose={() => {}} onUntrack={() => {}} untrackBusy={false}
    />,
  )
const LINK = 'href="#/move-series?source=old&amp;series=o1"'

describe('a series page that fails to load', () => {
  it('offers another site for a tracked series, whether the site or Baihe refused', () => {
    expect(show({ status: 'error', error: refused })).toContain(LINK)
    // A site Baihe no longer supports is refused before any run starts.
    expect(show({}, { startError: { ...refused, status: 404 } })).toContain(LINK)
  })

  it('offers it neither for a series that is not tracked nor for one that has not failed', () => {
    expect(show({ status: 'error', error: refused }, { row: null })).not.toContain(LINK)
    expect(show({})).not.toContain(LINK)
    expect(show({ busyOther: true }, { startError: refused })).not.toContain(LINK)
  })
})

describe('the open series meta line', () => {
  // The series top's cover asks the window whether the phone app loads covers; a server render has none.
  beforeAll(() => vi.stubGlobal('window', {}))
  afterAll(() => vi.unstubAllGlobals())
  const site = (health: string): SourceSummary => ({
    name: 'old', display_name: 'Old Site', homepage: '', content_types: [], languages: ['zh'],
    supports: { popular: false, latest: false, search: true, get_series: true, get_chapters: true, get_pages: false, download_page: false, get_chapter_text: false, get_audio_url: false, login: false },
    import_supported: false, auth_supported: false, supports_adult_toggle: false, enabled: true, adult_enabled: false, watermark_auto: true,
    health, has_saved_signin: false, pace: 'normal', fast_allowed: false, slowed_down: false, extension_only: false, failing_stages: [], needs_browser: false, filter_schema: {},
  })
  const result: SeriesResult = {
    kind: 'series', source: 'old', series_id: 'o1', info: null,
    chapters: [{ chapter_id: 'c1', title: 'Chapter 1', group: '' } as SeriesResult['chapters'][number]],
  }
  const loaded = (health: string) =>
    renderToStaticMarkup(
      <SeriesPanel
        open={{ source: 'old', series_id: 'o1', title: 'Owl Tales' }} display="Old Site" job={{ startError: null } as SourcesJob<SeriesResult>}
        view={{ status: 'done', result, error: null, busyOther: false } as SeriesView} tracked={null} remote={false}
        cleared={false} busyEnded={false} focusKey={0} showBack={false} onReload={() => {}} onClose={() => {}} onUntrack={() => {}} untrackBusy={false}
        sourceInfo={site(health)}
      />,
    )

  it('carries the site status phrase after the meta', () => {
    const html = loaded('yellow')
    expect(html).toContain('Old Site · 1 chapter')
    expect(html.indexOf('slow right now')).toBeGreaterThan(html.indexOf('Old Site · 1 chapter'))
    expect(loaded('green')).toContain('works well')
  })
})
