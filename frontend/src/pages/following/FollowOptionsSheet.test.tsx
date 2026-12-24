import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { SourceMigration, SourceSummary, TrackedSeries } from '../../types/sources'
import { followingRows } from './followingModel'
import { FollowOptions } from './FollowOptionsSheet'

const series = (over: Partial<TrackedSeries> = {}): TrackedSeries => ({
  source: 'old', series_id: 'o1', title: 'Owl Tales', url: '', drama_id: null, last_checked: 1, next_check_at: null, last_check_error: null,
  save_cbz: false, failing_saves: [], auto_import: null, extension_only: false, site_trouble: null, silent_since: null, ...over,
})
const site = (get_pages: boolean) => ({ name: 'old', display_name: 'Old Site', supports: { get_pages } }) as unknown as SourceSummary
const MOVE = {
  id: 7, kind: 'tracked', title: 'Owl Tales', old_source: 'older', old_series_id: 'x', new_source: 'old', new_series_id: 'o1', moved_at: 5, can_undo: true,
} as SourceMigration

function show(t: TrackedSeries, { canAct = true, moves = [] as SourceMigration[], sources = [site(true)] as SourceSummary[] | null, sitesFailed = false } = {}) {
  const { linked, online } = followingRows([t], [])
  return renderToStaticMarkup(
    <FollowOptions row={[...linked, ...online][0]} sources={sources} sitesFailed={sitesFailed} moves={moves} canAct={canAct} onTracked={() => {}} onUntracked={() => {}} onUndone={() => {}} />,
  )
}

describe("a tracked series' options", () => {
  it('links to the move, and suggests it when the site is the trouble', () => {
    const html = show(series({ site_trouble: 'silent' }))
    expect(html).toContain('href="#/move-series?source=old&amp;series=o1"')
    expect(html).toContain('Old Site isn&#x27;t answering. Move this series to another site.')
    expect(show(series())).not.toContain('Move this series to another site')
  })

  it('says when chapters keep failing to save and where to try again, not that the check failed', () => {
    const chapter = { chapter_id: 'c1', title: '', error: '', attempts: 3, last_attempt: null, error_category: 'site_down' }
    const html = show(series({ save_cbz: true, failing_saves: [chapter] }))
    expect(html).toContain('1 chapter keeps failing to save as CBZ.')
    expect(html).toContain('<a href="#/sources?source=old&amp;series=o1&amp;title=Owl%20Tales">Open the series</a>')
    expect(html).not.toContain('Last check failed')
    expect(show(series({ save_cbz: true, failing_saves: [chapter, { ...chapter, chapter_id: 'c2' }] }))).toContain('2 chapters keep failing to save as CBZ.')
    expect(show(series({ save_cbz: true }))).not.toContain('failing to save')
  })

  it('takes a move back only on the series it brought', () => {
    expect(show(series(), { moves: [MOVE] })).toContain('Undo move…')
    expect(show(series({ series_id: 'o2' }), { moves: [MOVE] })).not.toContain('Undo move…')
  })

  it('offers CBZ only for comics, and neither setting for a site Baihe no longer has', () => {
    expect(show(series())).toContain('Save new chapters as CBZ')
    expect(show(series(), { sources: [site(false)] })).not.toContain('Save new chapters as CBZ')
    const gone = show(series({ site_trouble: 'removed' }), { sources: [] })
    expect(gone).not.toContain('Save new chapters as CBZ')
    expect(gone).not.toContain('Auto-import into')
    expect(gone).toContain('Untrack…')
  })

  it('says so when the sites could not be loaded, and hides the CBZ switch', () => {
    const html = show(series(), { sources: null, sitesFailed: true })
    expect(html).toContain('Couldn&#x27;t load your titles.')
    expect(html).not.toContain('Save new chapters as CBZ')
  })

  it('still says what is wrong and opens the title, but changes nothing, without the right to import', () => {
    const html = show(series({ site_trouble: 'silent', drama_id: 5 }), { canAct: false, moves: [MOVE] })
    expect(html).toContain('Old Site isn&#x27;t answering.')
    expect(html).toContain('Changing this needs the Sources import right.')
    expect(html).toContain('href="#/drama/5"')
    for (const gone of ['Auto-import into', 'Save new chapters as CBZ', '#/move-series', 'Undo move…', 'Untrack…']) expect(html).not.toContain(gone)
  })
})
