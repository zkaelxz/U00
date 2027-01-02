import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { DramaDetail } from '../../api/types'
import { JobsContext } from '../../hooks/useJobs'
import type { TitleOverview } from '../../types/workspace'
import { TitleHead } from './TitleHead'
import type { TitleProgressInput } from './TitleTop'

const nav = vi.hoisted(() => ({ origin: null as { href: string; name: string } | null }))
vi.mock('../../nav/navHistory', () => ({ titleOrigin: () => nav.origin }))

beforeEach(() => {
  const localStorage = { getItem: () => null, setItem() {}, removeItem() {} }
  vi.stubGlobal('window', { location: { hash: '#/drama/3' }, localStorage, matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }) })
})
afterEach(() => {
  vi.unstubAllGlobals()
  nav.origin = null
})

const drama = {
  id: 3, title_en: 'The Lantern', title_zh: '灯笼', media_type: 'video_drama', source_language: 'zh', source_url: null,
  series_id: 7, episode_number: 3, has_cover_art: false, custom_tags: [],
} as unknown as DramaDetail
const facts: TitleOverview = {
  drama_id: 3, length_seconds: 2820, owner_name: 'Alex Example', private: false,
  cost: { total_usd: 0, translation_usd: 0, checks_usd: 0 },
  made: { made_at: null, speech_engine: null, speech_model: null, translation_engine: null, translation_model: null },
}
const base = { audioReady: true, exported: false, flowOn: false, onFlowProgress: () => {} }
const AT = {
  add: { ...base, audioReady: false, lineCount: 0, translatedCount: 0, riskCount: null },
  translate: { ...base, lineCount: 50, translatedCount: 20, riskCount: 0 },
  check: { ...base, lineCount: 50, translatedCount: 50, riskCount: 9 },
  export: { ...base, lineCount: 50, translatedCount: 50, riskCount: 0 },
  done: { ...base, lineCount: 50, translatedCount: 50, riskCount: 0, exported: true },
  doneUnchecked: { ...base, lineCount: 50, translatedCount: 50, riskCount: 9, exported: true },
  loading: { ...base, audioReady: null, lineCount: null, translatedCount: 0, riskCount: null },
} satisfies Record<string, TitleProgressInput>

const render = (progress: TitleProgressInput, over: { drama?: DramaDetail; phone?: boolean; facts?: TitleOverview | null } = {}) =>
  renderToStaticMarkup(
    <JobsContext.Provider value={{ jobs: [], error: null, polling: false, reload: () => {} }}>
      <TitleHead id={3} drama={over.drama ?? drama} title="The Lantern" progress={progress} facts={over.facts === undefined ? facts : over.facts} phone={over.phone ?? false}
        onJobFinished={() => {}} onView={() => {}} onCheck={() => {}} onSearch={() => {}} />
    </JobsContext.Provider>,
  )
const actions = (html: string) => {
  const from = html.indexOf('class="title-home-actions"')
  return [...html.slice(from, html.indexOf('ws-more-panel', from)).matchAll(/<(?:a|button|summary)\b[^>]*>(?:<span[^>]*>([^<]*)<\/span>)?([^<]*)</g)].map((m) => (m[2] || m[1]).trim())
}

describe('the title page head', () => {
  it('goes back to the page that opened the title, by its name, or to the Library when opened directly', () => {
    nav.origin = { href: '#/jobs', name: 'Jobs' }
    expect(render(AT.check)).toMatch(/<a [^>]*href="#\/jobs"[^>]*aria-label="Back to Jobs"[^>]*>.*Jobs<\/span><\/a>/)
    nav.origin = { href: '#/series/7', name: '' }
    expect(render(AT.check)).toMatch(/href="#\/series\/7"[^>]*aria-label="Back"[^>]*>.*<span class="ws-back-text">Back<\/span>/)
    nav.origin = null
    expect(render(AT.check)).toMatch(/href="#\/library"[^>]*aria-label="Back to Library"/)
  })

  it('shows the cover tile with the first character, the episode and name, and one meta line', () => {
    const html = render(AT.check)
    expect(html).toMatch(/<div class="title-home-cover"><div class="drama-tile [^"]*"[^>]*>灯<\/div><\/div>/)
    expect(html).toContain('>Ep 3 · The Lantern</h1>')
    expect(html).toContain('<p class="muted title-home-meta" data-testid="title-meta">Episode 3 · 47 min · Chinese to English · Alex Example&#x27;s · Shared</p>')
  })

  it('keeps a Watch or Listen button beside the step to do for a title with something to play', () => {
    const linked = { ...drama, media_type: null, original_media: 'video' } as unknown as DramaDetail
    expect(render(AT.translate, { drama: linked })).toMatch(/data-testid="watch-original"[^>]*>Watch</)
    expect(render(AT.translate, { drama: { ...linked, original_media: 'audio' } as unknown as DramaDetail })).toContain('>Listen<')
    expect(render(AT.translate, { drama: { ...linked, original_media: null } as unknown as DramaDetail })).not.toContain('watch-original')
  })

  it('has at most one status chip: the lines worth a look once every line has English', () => {
    expect(render(AT.check).match(/data-testid="title-status"/g)).toHaveLength(1)
    expect(render(AT.check)).toContain('>9 lines worth a look</span>')
    expect(render(AT.translate)).not.toContain('title-status')
    expect(render(AT.export)).not.toContain('title-status')
  })

  it('leads with the step to do until there is English, then with Watch with English and the step still to do', () => {
    expect(actions(render(AT.add))).toEqual(['Add media', '⋯'])
    expect(actions(render(AT.translate))).toEqual(['Translate 30 lines', '⋯'])
    expect(actions(render(AT.check))).toEqual(['Watch with English', 'Check the 9 lines', '⋯'])
    expect(actions(render(AT.export))).toEqual(['Watch with English', 'Export', '⋯'])
    expect(actions(render(AT.done))).toEqual(['Watch with English', '⋯'])
    expect(actions(render(AT.doneUnchecked))).toEqual(['Watch with English', 'Check the 9 lines', '⋯'])
  })

  it('leads with the step to do when there is no sound or video to watch, and waits while that is unknown', () => {
    expect(actions(render({ ...AT.check, audioReady: false }))).toEqual(['Check the 9 lines', '⋯'])
    expect(render({ ...AT.check, audioReady: false })).toMatch(/<button type="button" class="btn btn-primary">Check the 9 lines<\/button>/)
    expect(actions(render({ ...AT.export, audioReady: false }))).toEqual(['Export', '⋯'])
    const unknown = render({ ...AT.check, audioReady: null })
    expect(unknown).toContain('data-testid="title-main-pending"')
    expect(unknown).not.toContain('watch-english')
  })

  it('keeps the main buttons in the head on a phone too, on the Check step as on any other, with ⋯ after them', () => {
    const phoneActions = (html: string) => {
      const from = html.indexOf('class="title-home-actions"')
      return [...html.slice(from, html.indexOf('<dialog', from)).matchAll(/<(?:a|button)\b[^>]*>(?:<span[^>]*>([^<]*)<\/span>)?([^<]*)</g)].map((m) => (m[2] || m[1]).trim())
    }
    expect(phoneActions(render(AT.check, { phone: true }))).toEqual(['Watch with English', 'Check the 9 lines', '⋯'])
    expect(phoneActions(render(AT.translate, { phone: true }))).toEqual(['Translate 30 lines', '⋯'])
  })

  it('links Watch with English to the Watch page, as the primary button, with Check as a plain one', () => {
    const html = render(AT.check)
    expect(html).toContain('<a href="#/watch/3" data-testid="watch-english" class="btn btn-primary"><span aria-hidden="true">▶ </span>Watch with English</a>')
    expect(html).toMatch(/<button type="button" class="btn btn-secondary">Check the 9 lines<\/button>/)
  })

  it('holds the buttons\' place while the line count loads', () => {
    expect(render(AT.loading)).toContain('data-testid="title-main-pending"')
    expect(render(AT.loading)).not.toContain('watch-english')
  })

  it('groups the title\'s actions under Make and Manage in the ⋯ menu', () => {
    const html = render(AT.check)
    const menu = html.slice(html.indexOf('ws-more-panel'))
    expect(menu.indexOf('>Make</p>')).toBeLessThan(menu.indexOf('>Add media<'))
    expect(menu.indexOf('>Search the lines<')).toBeLessThan(menu.indexOf('>Manage</p>'))
    expect(menu.indexOf('>Manage</p>')).toBeLessThan(menu.indexOf('>Details<'))
    for (const name of ['Add media', 'Redo transcription', 'Search the lines', 'Details', 'Open folder', 'Add a source link']) expect(menu).toContain(`>${name}<`)
    expect(html).toContain('aria-label="Title actions"')
  })

  it('keeps the Guided | All tools switch in the head on a desktop; a phone has it in the ⋯ sheet instead', () => {
    const desktop = render(AT.check)
    expect(desktop.indexOf('Title view')).toBeLessThan(desktop.indexOf('title-home-actions'))
    const phone = render(AT.check, { phone: true })
    expect(phone).not.toContain('Title view')
    expect(phone).toContain('<button type="button" class="btn btn-secondary title-home-menu" aria-label="Title actions"><span aria-hidden="true">⋯</span></button>')
  })
})
