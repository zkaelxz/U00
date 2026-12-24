import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { SourceMigration, TrackedSeries } from '../../types/sources'
import { FollowedSeries } from './FollowedSeries'

const series = (over: Partial<TrackedSeries> = {}): TrackedSeries => ({
  source: 'old', series_id: 'o1', title: 'Owl Tales', url: '', drama_id: null, last_checked: 1, next_check_at: null, last_check_error: null,
  save_cbz: false, auto_import: null, extension_only: false, site_trouble: null, silent_since: null, ...over,
})
const MOVE = {
  id: 7, kind: 'tracked', title: 'Owl Tales', old_source: 'older', old_series_id: 'x', new_source: 'old', new_series_id: 'o1', moved_at: 5, can_undo: true,
} as SourceMigration

const show = (t: TrackedSeries, { canAct = true, moves = [] as SourceMigration[] } = {}) =>
  renderToStaticMarkup(
    <FollowedSeries
      tracked={[t]} moves={moves} sources={[]} display={() => 'Old Site'} canAct={canAct} onUntrack={() => {}} onTracked={() => {}} onUndone={() => {}}
      untrackBusy={null} untrackError={null} clearUntrackError={() => {}}
    />,
  )

describe('a tracked series row', () => {
  it('links to the move, and suggests it when the site is the trouble', () => {
    const html = show(series({ site_trouble: 'removed' }))
    expect(html).toContain('href="#/move-series?source=old&amp;series=o1"')
    expect(html).toContain('Baihe no longer supports Old Site. Move this series to another site.')
    expect(show(series())).not.toContain('Move this series to another site')
  })

  it('takes a move back only on the series it brought', () => {
    expect(show(series(), { moves: [MOVE] })).toContain('Undo move…')
    expect(show(series({ series_id: 'o2' }), { moves: [MOVE] })).not.toContain('Undo move…')
  })

  it('still says what is wrong, but offers neither, without the right to import', () => {
    const html = show(series({ site_trouble: 'removed' }), { canAct: false, moves: [MOVE] })
    expect(html).toContain('Baihe no longer supports Old Site.')
    expect(html).not.toContain('#/move-series')
    expect(html).not.toContain('Undo move…')
  })
})
