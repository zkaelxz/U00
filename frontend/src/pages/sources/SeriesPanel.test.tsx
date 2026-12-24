import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { SeriesResult, TrackedSeries } from '../../types/sources'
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
