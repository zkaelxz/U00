import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { SeriesAutoRun, SeriesPageData } from '../../api/series'
import { AutoRunBody } from './AutoRunCard'

const page: SeriesPageData = {
  id: 3, name: 'Saga', is_private: false, owned_by_me: false, can_edit: true, has_instructions: false,
  glossary_term_count: 0, character_count: 0, speaker_mode: 'auto', titles: [],
}

const run = (over: Partial<SeriesAutoRun>): SeriesAutoRun => ({
  series_id: 3, on: true, ceiling_usd: 2, spent_usd: 0.5, left_usd: 1.5, reviewed: false,
  hold: 'Ep 1 is done. Check its subtitles; press Continue to run the rest.', hold_kind: 'review',
  current_drama_id: null, episodes_run: 1, can_steer: true, ...over,
})

const render = (r: SeriesAutoRun, data = page) =>
  renderToStaticMarkup(<AutoRunBody data={data} run={r} onChange={() => {}} />)

describe('series auto-run card', () => {
  it('offers Continue and Save ceiling to whoever switched it on', () => {
    const html = render(run({}))
    expect(html).toContain('>Continue</button>')
    expect(html).toContain('>Save ceiling</button>')
    expect(html).not.toContain('series-auto-not-starter')
  })

  it('lets another editor only turn it off', () => {
    const html = render(run({ can_steer: false }))
    expect(html).not.toContain('>Continue</button>')
    expect(html).not.toContain('>Save ceiling</button>')
    expect(html).toContain('>Turn off</button>')
    expect(html).toMatch(/data-testid="series-auto-ceiling"[^>]*disabled|disabled[^>]*data-testid="series-auto-ceiling"/)
    expect(html).toContain('series-auto-not-starter')
  })

  it('lets any editor turn it on when it is off', () => {
    const html = render(run({ on: false, hold: '', hold_kind: '', can_steer: false }))
    expect(html).toContain('>Turn on</button>')
    expect(html).not.toContain('series-auto-not-starter')
  })
})
