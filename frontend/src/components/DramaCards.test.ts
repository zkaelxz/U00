import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { DramaSummary } from '../api/types'
import { showFold } from '../pages/libraryForm'
import { DramaCards } from './DramaCards'

const drama = (over: Partial<DramaSummary>): DramaSummary =>
  ({
    id: 7, title_en: 'Moonlit', title_zh: '月光', status: 'translated', source_language: 'zh',
    media_type: 'audio_drama', custom_tags: ['fav'], ...over,
  }) as DramaSummary

const html = (items: DramaSummary[], selectedId: number | null = null) =>
  renderToStaticMarkup(createElement(DramaCards, { items, selectedId, onSelect: () => {} }))

describe('DramaCards', () => {
  it('counts unread chapters, else new chapters, in the cover corner and says Tracked for a followed title', () => {
    expect(html([drama({ unread_chapters: 4, new_chapters: 2, followed: true })])).toMatch(/drama-tile-count">4</)
    expect(html([drama({ new_chapters: 2 })])).toMatch(/drama-tile-count">2</)
    expect(html([drama({ unread_chapters: 250 })])).toContain('99+')
    const quiet = html([drama({})])
    expect(quiet).not.toContain('drama-tile-count')
    expect(quiet).not.toContain('Tracked')
    expect(html([drama({ followed: true })])).toContain('>Tracked<')
  })

  it('links the title to the workspace, with Listen and Details as quiet buttons on an audio title', () => {
    const out = html([drama({})])
    // The title attribute carries the whole name when the card clamps it to two lines.
    expect(out).toContain('href="#/drama/7" title="Moonlit">Moonlit</a>')
    expect(out).toContain('月光')
    expect(out).toContain('aria-label="Details: Moonlit"')
    expect(out).toContain('href="#/watch/7" aria-label="Listen Moonlit" class="btn btn-ghost btn-sm drama-card-read"')
    expect(out).not.toContain('btn-primary')
  })

  it('names the quiet button by the kind of title: Watch a video, Read a novel', () => {
    expect(html([drama({ media_type: 'video_drama' })])).toContain('href="#/watch/7" aria-label="Watch Moonlit" class="btn btn-ghost btn-sm drama-card-read">Watch<')
    expect(html([drama({ media_type: 'novel' })])).toContain('href="#/read/7" aria-label="Read Moonlit" class="btn btn-ghost btn-sm drama-card-read">Read<')
  })

  it('says Continue instead of Read for a text title with a saved reading position, and keeps Watch or Listen on the rest', () => {
    const out = renderToStaticMarkup(createElement(DramaCards, {
      items: [drama({}), drama({ id: 8, title_en: 'Other', media_type: 'novel' })], selectedId: null, onSelect: () => {}, continuing: new Set([7, 8]),
    }))
    expect(out).toContain('href="#/watch/7" aria-label="Listen Moonlit"')
    expect(out).toContain('href="#/read/8" aria-label="Continue Other"')
  })

  it('shows humanized badges, the type and the tile character', () => {
    const out = html([drama({})])
    expect(out).toContain('<span class="pill pill-accent">Translated</span>')
    expect(out).toContain('<span class="pill pill-neutral">Chinese</span>')
    expect(out).toContain('Audio drama')
    expect(out).toContain('aria-hidden="true" lang="zh">月</div>')
    expect(out).not.toMatch(/audio_drama|>zh</)
  })

  it('badges new chapters, singular and plural, nothing at zero', () => {
    expect(html([drama({ new_chapters: 1 })])).toContain('1 new chapter<')
    expect(html([drama({ new_chapters: 3 })])).toContain('3 new chapters<')
    expect(html([drama({ new_chapters: 0 })])).not.toContain('new chapter')
  })

  it('shows line progress and the next stage, nothing without lines', () => {
    const out = html([drama({ line_count: 40, translated_count: 8, status: 'aligned' })])
    expect(out).toContain('32 left')
    expect(out).toContain('width:20%')
    expect(out).toContain('href="#/drama/7/translate" aria-label="Translate Moonlit"')
    const done = html([drama({ line_count: 40, translated_count: 40, status: 'translated' })])
    expect(done).toContain('40 translated')
    expect(done).toContain('href="#/drama/7/review" aria-label="Review Moonlit"')
    const none = html([drama({ line_count: 0, translated_count: 0 })])
    expect(none).not.toContain('card-progress')
    expect(none).not.toContain('drama-card-next')
    expect(html([drama({ line_count: 4, translated_count: 4, status: 'exported' })])).not.toContain('drama-card-next')
  })

  it('shows two tags then +N', () => {
    const out = html([drama({ custom_tags: ['a', 'b', 'c', 'd'] })])
    expect(out).toContain('>a</span>')
    expect(out).toContain('>b</span>')
    expect(out).not.toContain('>c</span>')
    expect(out).toContain('>+2</span>')
  })

  it('falls back to the id when neither name is set, and marks the selection', () => {
    const out = html([drama({ title_en: null, title_zh: null })], 7)
    expect(out).toContain('>#7</a>')
    expect(out).toContain('class="drama-card selected"')
  })

  it('select mode: checkboxes instead of links and Details', () => {
    const out = renderToStaticMarkup(createElement(DramaCards, {
      items: [drama({}), drama({ id: 8, title_en: 'Other' })], selectedId: null, onSelect: () => {},
      selectMode: true, checked: new Set([7]), onToggle: () => {},
    }))
    expect(out).toContain('aria-label="Select Moonlit"')
    expect(out).toContain('aria-label="Select Moonlit" checked=""')
    expect(out).not.toContain('href=')
    expect(out).not.toContain('Details')
  })
})

describe('showFold', () => {
  it('hides empty sections but not loading, populated or failed ones', () => {
    expect(showFold(0, null)).toBe(false)
    expect(showFold(undefined, null)).toBe(true)
    expect(showFold(3, null)).toBe(true)
    expect(showFold(0, new Error('boom'))).toBe(true)
  })
})
