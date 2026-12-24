import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { moveTracked } from '../../api/sources'
import type { TrackedSeries } from '../../types/sources'
import { MoveHere } from './MoveHere'

const t: TrackedSeries = {
  source: 'old', series_id: 'o1', title: 'Old title', url: '', drama_id: 3, last_checked: null, next_check_at: null,
  last_check_error: null, save_cbz: false, failing_saves: [], auto_import: null, extension_only: false,
}
const show = (candidates: { tracked: TrackedSeries; label: string }[]) =>
  renderToStaticMarkup(
    <MoveHere source="new" seriesId="n1" title="New" candidates={candidates} onMoved={() => {}} />,
  )

describe('MoveHere', () => {
  it('offers each tracked title and no move until one is picked and compared', () => {
    const html = show([{ tracked: t, label: 'Old title · Old' }])
    expect(html).toContain('Move a tracked title here')
    expect(html).toContain('Old title · Old')
    expect(html).not.toContain('Move here…')
  })

  it('shows nothing when no tracked title could move', () => {
    expect(show([])).toBe('')
  })
})

describe('moveTracked', () => {
  it('names both series and answers with the tracked list, the move and the matched chapters', async () => {
    const done = { tracked: [t], migration_id: 7, pairs: [{ old_chapter_id: 'a1', new_chapter_id: 'b1' }] }
    const fetcher = vi.fn(async () => new Response(JSON.stringify(done), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    expect(await moveTracked(t, 'new', 'n1', fetcher as unknown as typeof fetch)).toEqual(done)
    const [url, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toContain('/api/sources/tracked/move')
    expect(JSON.parse(String(init.body))).toEqual({ source: 'old', series_id: 'o1', new_source: 'new', new_series_id: 'n1' })
  })
})
