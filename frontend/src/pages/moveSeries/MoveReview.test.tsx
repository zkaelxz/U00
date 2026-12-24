import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import type { MovingSeries, SourceMovePreview } from '../../types/sources'
import { useSourcesJob } from '../sources/useSourcesJob'
import { FindMatches } from './FindMatches'
import { MoveReview } from './MoveReview'

vi.mock('../sources/useSourcesJob', () => ({ useSourcesJob: vi.fn() }))

const chapters = (n: number) => Array.from({ length: n }, (_, i) => ({ title: `Chapter ${i + 1}` })) as SourceMovePreview['matched']
const PREVIEW = {
  source: 'new', series_id: 'n1', drama_id: null, matched: chapters(10), only_old: [], new: chapters(3), match_ratio: 1, ambiguous: 0,
  mark_new_seen_default: false, save_folder: 'adopt', warnings: [],
} as SourceMovePreview

const show = (over: Partial<SourceMovePreview> = {}, kind: MovingSeries['kind'] = 'tracked') =>
  renderToStaticMarkup(
    <MoveReview
      from={{ kind, source: 'old', series_id: 'o1' }} name="Owl Tales" oldSite="Old Site" site="New Site" to={{ source: 'new', series_id: 'n1' }}
      preview={{ ...PREVIEW, ...over }} onMoved={() => {}} onCompareAgain={() => {}}
    />,
  )
// The two radio buttons in order: announce, already seen.
const picked = (html: string) => [...html.matchAll(/<input[^>]*type="radio"[^>]*>/g)].map(([tag]) => tag.includes('checked'))

describe('MoveReview', () => {
  it('starts the choice about new chapters where the server suggests', () => {
    expect(picked(show())).toEqual([true, false])
    expect(picked(show({ mark_new_seen_default: true }))).toEqual([false, true])
  })

  it('has no such choice without new chapters or for a folder, which announces nothing', () => {
    expect(picked(show({ new: [] }))).toEqual([])
    expect(picked(show({}, 'saved'))).toEqual([])
  })

  it('lists a few chapter names and the warnings of the server', () => {
    const html = show({ warnings: ["2 chapters can't be told apart."] })
    expect(html).toContain('Chapter 8, and 2 more')
    expect(html).toContain('2 chapters can&#x27;t be told apart.')
    expect(html).toContain('aria-label="Move Owl Tales"')
  })

  it('offers no button for a folder the server will not hand over', () => {
    expect(show({}, 'saved')).toContain('Continue from New Site…')
    const html = show({ save_folder: 'separate' }, 'saved')
    expect(html).not.toContain('<button')
    expect(html).toContain('can&#x27;t be continued from New Site')
    // A tracked series still moves; only its new files go to the other folder.
    expect(show({ save_folder: 'separate' })).toContain('aria-label="Move Owl Tales"')
  })
})

describe('FindMatches', () => {
  it('leaves only Cancel while another series is being searched for', () => {
    vi.mocked(useSourcesJob).mockReturnValue({ status: 'running', runningFor: { source: 'other', series_id: 'x' } } as unknown as ReturnType<typeof useSourcesJob>)
    const html = renderToStaticMarkup(
      <FindMatches moving={{ kind: 'tracked', source: 'old', series_id: 'o1' }} own="Owl Tales" display={(s) => s} remote={false} hidden={false} onPick={() => {}} />,
    )
    expect(html).toContain('Baihe is still searching for another series.')
    expect(html).toContain('Cancel it')
    expect(html).toMatch(/<button type="submit"[^>]*disabled=""[^>]*>Search</)
  })
})
