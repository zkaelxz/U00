import type { ReactElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { DramaDetail } from '../../api/types'
import { JobsContext } from '../../hooks/useJobs'
import type { QueueView } from './stages/review/checkQueueModel'
import type { StepKey } from './stepModel'
import { kindBadgeText } from './titleKind'
import { TitleTop, type TitleProgressInput } from './TitleTop'

afterEach(() => vi.unstubAllGlobals())

function browser(phone: boolean) {
  const localStorage = { getItem: () => null, setItem() {}, removeItem() {} }
  vi.stubGlobal('window', { location: { hash: '#/drama/3' }, localStorage, matchMedia: () => ({ matches: phone, addEventListener() {}, removeEventListener() {} }) })
}

const drama = { id: 3, title_en: 'Signal', media_type: 'audio_drama', source_language: 'zh', source_url: null } as unknown as DramaDetail
const base = { audioReady: true, exported: false, riskCount: 3, flowOn: false, onFlowProgress: () => {} }
// One progress per current step; Export is never current on its own (Check is done only once the title is exported).
const AT: Record<Exclude<StepKey, 'export'>, TitleProgressInput> = {
  add: { ...base, audioReady: false, lineCount: 0, translatedCount: 0 },
  transcribe: { ...base, lineCount: 0, translatedCount: 0 },
  translate: { ...base, lineCount: 24, translatedCount: 23 },
  check: { ...base, lineCount: 24, translatedCount: 24 },
}

const withJobs = (el: ReactElement) =>
  renderToStaticMarkup(<JobsContext.Provider value={{ jobs: [], error: null, polling: false, reload: () => {} }}>{el}</JobsContext.Provider>)
const render = (progress: TitleProgressInput, page: { home?: boolean; openStep?: StepKey | null; badge?: boolean; drama?: DramaDetail; onCheck?: () => void; onSearch?: () => void; position?: { at: number; total: number } | null; queueView?: QueueView | null } = {}) =>
  withJobs(
    <TitleTop id={3} drama={page.drama ?? drama} title="Signal" back={{ href: '#/library', label: 'Back to Library', text: 'Library' }}
      badge={page.badge} home={page.home} openStep={page.openStep ?? null} onCheck={page.onCheck} onSearch={page.onSearch} position={page.position} queueView={page.queueView} onQueueView={() => {}} onJobFinished={() => {}} onView={() => {}} progress={progress} />,
  )

// Where the phone draws the main button: in the panel the steps button opens, or on the page under the header.
function phoneMain(html: string): 'panel' | 'page' {
  expect(html.match(/class="title-main-row"/g)).toHaveLength(1)
  // The steps panel is the second of the two: More's panel comes first.
  const from = html.lastIndexOf('class="steps-fold-body"')
  const panel = html.slice(from, html.indexOf('class="steps-fold-controls"', from))
  return panel.includes('title-main-row') ? 'panel' : 'page'
}

describe('the phone\'s main button', () => {
  it('on the title page, sits in the steps panel on the Check step and under the header on every other step', () => {
    browser(true)
    expect(phoneMain(render(AT.add, { home: true }))).toBe('page')
    expect(phoneMain(render(AT.transcribe, { home: true }))).toBe('page')
    expect(phoneMain(render(AT.translate, { home: true }))).toBe('page')
    expect(phoneMain(render(AT.check, { home: true }))).toBe('panel')
  })

  it('on Review, sits in the steps panel whatever the current step', () => {
    browser(true)
    for (const progress of Object.values(AT)) expect(phoneMain(render(progress, { openStep: 'check' }))).toBe('panel')
  })

  it('on the other stage pages, sits under the header, even on the Check step', () => {
    browser(true)
    expect(phoneMain(render(AT.check, { openStep: 'translate' }))).toBe('page')
    expect(phoneMain(render(AT.check, { openStep: 'export' }))).toBe('page')
    expect(phoneMain(render(AT.translate, { openStep: 'export' }))).toBe('page')
  })
})

describe('the main button on the current step\'s own page', () => {
  it('is left out, on a phone and a desktop, since that page shows the step\'s own button', () => {
    for (const phone of [true, false]) {
      browser(phone)
      expect(render(AT.translate, { openStep: 'translate' })).not.toContain('title-main-row')
      expect(render(AT.add, { openStep: 'add' })).not.toContain('title-main-row')
      expect(render({ ...AT.transcribe, lineCount: null }, { openStep: 'transcribe' })).not.toContain('title-main-row')
      expect(render(AT.translate, { openStep: 'export' })).toContain('>Translate 1 line</a>')
    }
  })

  it('stays for Check, which opens the queue in place, and for the one-button run, ready or under way', () => {
    browser(false)
    expect(render(AT.check, { openStep: 'check', onCheck: () => {} })).toMatch(/<button type="button" class="[^"]*">Check the 3 lines<\/button>/)
    expect(render({ ...AT.transcribe, flowOn: true }, { openStep: 'transcribe' })).toContain('>Transcribe and build glossary</button>')
    // Audio attached: the button is the run itself, and a stopped run's Continue and See details are on it.
    expect(render(AT.transcribe, { openStep: 'transcribe' })).toContain('>Transcribe and build glossary</button>')
  })
})

describe('the kind badge', () => {
  it('names the kind and the languages when the source language has a label', () => {
    expect(kindBadgeText('audio_drama', 'zh')).toBe('Audio drama · Chinese to English')
    expect(kindBadgeText('video_drama', 'KO')).toBe('Video drama · Korean to English')
    expect(kindBadgeText('anime', 'zh-hant')).toBe('Anime · Chinese (Traditional) to English')
  })

  it('is just the kind for a language without a label, for English, and with no language', () => {
    expect(kindBadgeText('audio_drama', 'vi')).toBe('Audio drama')
    expect(kindBadgeText('audio_drama', 'en')).toBe('Audio drama')
    expect(kindBadgeText('audio_drama', '')).toBe('Audio drama')
    expect(kindBadgeText('audio_drama', null)).toBe('Audio drama')
    expect(kindBadgeText('audio_drama', undefined)).toBe('Audio drama')
  })

  it('is a chip inside the name\'s block, after the name and before the buttons, on a desktop, and not on a phone', () => {
    browser(false)
    const html = render(AT.check, { home: true, badge: true })
    expect(html).toContain('<h1 data-testid="drama-title" title="Signal">Signal</h1><span class="title-top-kind" data-testid="title-kind">Audio drama · Chinese to English</span></div>')
    expect(html.indexOf('data-testid="title-kind"')).toBeLessThan(html.indexOf('class="title-top-actions"'))
    expect(render(AT.check, { home: true, badge: true, drama: { ...drama, source_language: 'vi' } })).toContain('data-testid="title-kind">Audio drama</span>')
    expect(render(AT.check, { openStep: 'translate' })).not.toContain('title-kind')
    browser(true)
    expect(render(AT.check, { home: true, badge: true })).not.toContain('title-kind')
  })
})

describe('the main button where the lines are', () => {
  it('opens the queue in place instead of linking to Review when the page gives it onCheck', () => {
    browser(false)
    const html = render(AT.check, { home: true, onCheck: () => {} })
    expect(html).toMatch(/<button type="button" class="[^"]*">Check the 3 lines<\/button>/)
    expect(render(AT.check, { home: true })).toMatch(/<a [^>]*href="#\/drama\/3\/review"[^>]*>Check the 3 lines<\/a>/)
  })

  it('keeps the one-button flow once it has started, after the lines arrive', () => {
    browser(false)
    expect(render({ ...AT.translate, flowOn: true }, { home: true })).toMatch(/<button type="button" class="[^"]*">Transcribe and build glossary<\/button>/)
    expect(render(AT.translate, { home: true })).toContain('>Translate 1 line</a>')
  })
})

describe('the header\'s buttons on a desktop', () => {
  const actions = (html: string) => html.slice(html.indexOf('class="title-top-actions"'), html.indexOf('class="title-top-more-row"'))
  const names = (html: string) => [...html.matchAll(/<(?:a|button)\b[^>]*>([^<]+)</g)].map((m) => m[1])

  const moreRow = (html: string) => html.slice(html.indexOf('class="title-top-more-row"'), html.indexOf('class="title-steps"'))

  it('are the Simple | Full switch and More, with the title\'s other controls in More\'s row', () => {
    browser(false)
    const html = render(AT.check, { home: true, onSearch: () => {} })
    expect(names(actions(html))).toEqual(['More'])
    expect(actions(html).indexOf('Title view')).toBeLessThan(actions(html).indexOf('>More<'))
    expect(names(moreRow(html))).toEqual(['Add media', 'Redo transcription', 'Glossary', 'Search', 'Open folder', 'Add a source link'])
  })

  it('offer Search only for a title with lines, and only where something can answer it', () => {
    browser(false)
    expect(names(moreRow(render(AT.transcribe, { home: true, onSearch: () => {} })))).not.toContain('Search')
    expect(names(moreRow(render(AT.check, { home: true })))).not.toContain('Search')
  })

  it('have the switch in the header row and not in More\'s row', () => {
    browser(false)
    expect(moreRow(render(AT.check, { home: true, onSearch: () => {} }))).not.toContain('Title view')
  })

  it('leave a slot in More\'s row where an audio title\'s Player button is drawn', () => {
    browser(false)
    expect(render(AT.check, { home: true })).toContain('class="title-top-player"')
  })
})

describe('the phone\'s header', () => {
  const place = { at: 1, total: 3 }
  const names = (html: string) => [...html.matchAll(/<(?:a|button)\b[^>]*>([^<]+)</g)].map((m) => m[1])
  const panels = (html: string) => {
    const more = html.indexOf('class="steps-fold-body"')
    const steps = html.indexOf('class="steps-fold-body"', more + 1)
    return { more: html.slice(more, steps), steps: html.slice(steps) }
  }

  it('has More at the right of the name, and the steps button under it holding the step and the open card\'s place', () => {
    browser(true)
    const html = render(AT.check, { home: true, onSearch: () => {}, position: place })
    const header = html.slice(html.indexOf('<header'), html.indexOf('</header>'))
    expect(header.indexOf('data-testid="drama-title"')).toBeLessThan(header.indexOf('>More</button>'))
    expect(header.indexOf('>More</button>')).toBeLessThan(header.indexOf('steps-fold-toggle'))
    expect(header).toContain('<span>Step 4 of 5 · Review</span> <span class="steps-fold-position" data-testid="queue-position">1 of 3 to look at</span>')
    expect(header).toContain('aria-hidden="true"><div class="title-top-progress-fill" style="width:33.33333333333333%"></div>')
  })

  it('has neither the place nor the bar when no card is open', () => {
    browser(true)
    const html = render(AT.check, { home: true, onSearch: () => {} })
    expect(html).not.toContain('queue-position')
    expect(html).not.toContain('title-top-progress')
  })

  it('puts Add media, Redo transcription, Glossary, Search, Open folder, the source link and the Player slot in More, and the steps and the switch in the steps panel', () => {
    browser(true)
    const { more, steps } = panels(render(AT.check, { home: true, onSearch: () => {} }))
    expect(names(more)).toEqual(['Add media', 'Redo transcription', 'Glossary', 'Search', 'Open folder', 'Add a source link'])
    expect(more).toContain('class="title-top-player"')
    expect(more).not.toContain('Title view')
    expect(steps).toContain('class="title-steps"')
    expect(steps).toContain('Title view')
    expect(steps).not.toContain('>Search<')
  })
  it('has a row in the steps panel that goes to All from the queue and back to the check from All, and none on a desktop', () => {
    browser(true)
    expect(names(panels(render(AT.check, { openStep: 'check', queueView: { on: true, all: 120 } })).steps)).toContain('All lines (120)')
    expect(names(panels(render(AT.check, { openStep: 'check', queueView: { on: false, all: 120 } })).steps)).toContain('Back to the check')
    const without = render(AT.check, { openStep: 'check' })
    expect(without).not.toContain('steps-fold-view')
    browser(false)
    expect(render(AT.check, { openStep: 'check', queueView: { on: true, all: 120 } })).not.toContain('All lines')
  })

  it('leaves the Check button out of the steps panel beside Back to the check, and keeps it beside All lines', () => {
    browser(true)
    const check = 'Check the 3 lines'
    expect(names(panels(render(AT.check, { openStep: 'check', onCheck: () => {}, queueView: { on: false, all: 120 } })).steps)).not.toContain(check)
    expect(names(panels(render(AT.check, { openStep: 'check', onCheck: () => {}, queueView: { on: true, all: 120 } })).steps)).toContain(check)
    expect(names(panels(render(AT.check, { openStep: 'check', onCheck: () => {} })).steps)).toContain(check)
    // Another step's button is not a way to the queue, so it stays.
    expect(names(panels(render(AT.translate, { openStep: 'check', onCheck: () => {}, queueView: { on: false, all: 120 } })).steps)).toContain('Translate 1 line')
  })

  it('keeps one way to the queue in the steps panel when the title\'s count and the lines\' count disagree', () => {
    browser(true)
    const queueWays = (html: string) => names(panels(html).steps).filter((n) => n === 'Back to the check' || /^Check the/.test(n))
    const page = { openStep: 'check' as const, onCheck: () => {} }
    // The lines still list some, the title counts none: Back to the check, and Export under the header.
    const noneByTitle = render({ ...AT.check, riskCount: 0 }, { ...page, queueView: { on: false, all: 120 } })
    expect(queueWays(noneByTitle)).toEqual(['Back to the check'])
    expect(phoneMain(noneByTitle)).toBe('page')
    // The lines list none (no row reported), the title still counts some: the Check button.
    expect(queueWays(render(AT.check, { ...page, queueView: null }))).toEqual(['Check the 3 lines'])
    // Either count unknown yet.
    expect(queueWays(render({ ...AT.check, riskCount: null }, { ...page, queueView: { on: false, all: null } }))).toEqual(['Back to the check'])
    expect(queueWays(render({ ...AT.check, riskCount: null }, { ...page, queueView: null }))).toEqual(['Check the lines'])
  })
})

describe('while the line count loads', () => {
  const loading: TitleProgressInput = { ...base, audioReady: null, lineCount: null, translatedCount: 0, riskCount: null }

  it('holds the main button\'s place so the page does not jump when it arrives', () => {
    for (const phone of [false, true]) {
      browser(phone)
      expect(render(loading)).toContain('data-testid="title-main-pending"')
      expect(render(AT.translate)).not.toContain('title-main-pending')
    }
  })

  it('holds no place when the count failed to load, since no button will arrive', () => {
    browser(false)
    expect(render({ ...loading, countFailed: true })).not.toContain('title-main-pending')
  })

  it('draws no placeholder once the flow has taken over the button', () => {
    browser(false)
    expect(render({ ...loading, flowOn: true })).not.toContain('title-main-pending')
  })
})
