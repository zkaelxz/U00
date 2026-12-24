import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { SourceFailedChapter } from '../../types/sources'
import { ChapterSave, FailingSaves } from './ChapterSave'
import type { SaveRun } from './useSaveRun'

const failing = (id: string, over: Partial<SourceFailedChapter> = {}): SourceFailedChapter => ({
  chapter_id: id, title: `Chapter ${id}`, error: '', attempts: 3, last_attempt: null, error_category: 'site_down', ...over,
})
const idle: SaveRun = {
  job: { startError: null, message: null, progress: null, clearStartError: () => {} } as SaveRun['job'],
  block: 'chosen', running: false, result: null, failed: null, save: () => {}, shows: () => false,
}
// A save that `block` started and that is still going.
const saving = (block: SaveRun['block']): SaveRun => ({ ...idle, block, running: true, shows: (by) => by === block })
const show = (list: SourceFailedChapter[], { busy = false, run = idle } = {}) =>
  renderToStaticMarkup(<FailingSaves run={run} display="Alpha" failing={list} busy={busy} />)

describe('FailingSaves', () => {
  it('names each chapter, why it keeps failing, and a Retry', () => {
    const html = show([failing('2')])
    expect(html).toContain('1 chapter not saved as CBZ.')
    expect(html).toContain('Chapter 2')
    expect(html).toContain('Keeps failing: site error · tried 3 times')
    expect(html).toContain('aria-label="Retry saving Chapter 2"')
    expect(html).not.toContain('Retry all')
  })

  it('offers Retry all for more than one, and holds them while an import runs', () => {
    expect(show([failing('2'), failing('3')])).toContain('Retry all 2')
    expect(show([failing('2')], { busy: true })).toContain('disabled=""')
    expect(show([failing('2')])).not.toContain('disabled=""')
  })

  it('says how many Retry all sends when that is not all of them', () => {
    const many = (n: number) => Array.from({ length: n }, (_, i) => failing(String(i)))
    expect(show(many(250))).toContain('Retries the first 200 of 250; run it again for the rest.')
    expect(show(many(200))).not.toContain('Retries the first')
  })

  it('shows nothing when nothing keeps failing, unless its own Retry is running', () => {
    expect(show([])).toBe('')
    expect(show([], { run: saving('chosen') })).toBe('')
    expect(show([], { run: saving('failing') })).toContain('Cancel')
  })
})

describe('one save at a time', () => {
  const chapters = [{ chapter_id: '1', title: 'Chapter 1', group: '', url: '' }]
  const save = (run: SaveRun) =>
    renderToStaticMarkup(<ChapterSave run={run} display="Alpha" chapters={chapters} selected={['1']} busy={false} />)

  it('holds the other block, and only the one that started it shows how it goes', () => {
    const waiting = save(saving('failing'))
    expect(waiting).toContain('disabled=""')
    expect(waiting).toContain('Save 1 chapter as CBZ')
    expect(waiting).not.toContain('Cancel')
    expect(save(saving('chosen'))).toContain('Cancel')

    const held = show([failing('2')], { run: saving('chosen') })
    expect(held).toContain('disabled=""')
    expect(held).not.toContain('Cancel')
  })
})
