import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { SourceFailedChapter } from '../../types/sources'
import { FailingSaves } from './ChapterSave'

const failing = (id: string, over: Partial<SourceFailedChapter> = {}): SourceFailedChapter => ({
  chapter_id: id, title: `Chapter ${id}`, error: '', attempts: 3, last_attempt: null, error_category: 'site_down', ...over,
})
const show = (list: SourceFailedChapter[], busy = false) =>
  renderToStaticMarkup(<FailingSaves source="alpha" seriesId="a0" display="Alpha" failing={list} busy={busy} onEnded={() => {}} />)

describe('FailingSaves', () => {
  it('names each chapter, why it keeps failing, and a Retry', () => {
    const html = show([failing('2')])
    expect(html).toContain('1 chapter not saved as CBZ.')
    expect(html).toContain('Chapter 2')
    expect(html).toContain('Keeps failing: site down · tried 3 times')
    expect(html).toContain('aria-label="Retry saving Chapter 2"')
    expect(html).not.toContain('Retry all')
  })

  it('offers Retry all for more than one, and holds them while an import runs', () => {
    expect(show([failing('2'), failing('3')])).toContain('Retry all 2')
    expect(show([failing('2')], true)).toContain('disabled=""')
    expect(show([failing('2')])).not.toContain('disabled=""')
  })

  it('shows nothing when nothing keeps failing', () => {
    expect(show([])).toBe('')
  })
})
