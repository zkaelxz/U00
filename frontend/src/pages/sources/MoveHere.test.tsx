import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { TrackedSeries } from '../../types/sources'
import { MoveHere } from './MoveHere'

const t: TrackedSeries = {
  source: 'old', series_id: 'o1', title: 'Old title', url: '', drama_id: 3, last_checked: null, next_check_at: null,
  last_check_error: null, save_cbz: false, failing_saves: [], auto_import: null, extension_only: false, site_trouble: null, silent_since: null,
}
const show = (candidates: { tracked: TrackedSeries; site: string }[]) =>
  renderToStaticMarkup(<MoveHere to={{ source: 'new', series_id: 'n1', title: 'New' }} site="New Site" candidates={candidates} onTracked={() => {}} />)

describe('MoveHere', () => {
  it('offers each tracked title and no move until one is picked and compared', () => {
    const html = show([{ tracked: t, site: 'Old Site' }])
    expect(html).toContain('Move a tracked title here')
    expect(html).toContain('Old title · Old Site')
    expect(html).not.toContain('move-preview')
  })

  it('shows nothing when no tracked title could move', () => {
    expect(show([])).toBe('')
  })
})
