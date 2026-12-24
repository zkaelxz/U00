import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { JobsContext } from '../../../hooks/useJobs'
import { DEFAULT_VIDEO_CHOICES, usableVideoChoices, type VideoChoices } from '../exportForm'
import { ExportVideoBlock } from './ExportMedia'

vi.mock('../StageContext', () => ({
  useStage: () => ({ dramaId: 7, drama: { media_type: 'video', content_mode: null } }),
}))

function form(over: Partial<VideoChoices> = {}, { hasDub = false, reason = null as string | null } = {}) {
  const html = renderToStaticMarkup(
    <JobsContext.Provider value={{ jobs: [], error: null, polling: false, reload: () => {} }}>
      <ExportVideoBlock
        choices={usableVideoChoices({ ...DEFAULT_VIDEO_CHOICES, ...over }, hasDub)}
        onChange={() => {}}
        hasDub={hasDub}
        request={() => ({ error: 'not started here' })}
        reason={reason}
        opening
        startError={null}
        onStartError={() => {}}
      />
    </JobsContext.Provider>,
  )
  const labels = [...html.matchAll(/<label for="[^"]*">([^<]*)<\/label>/g)].map((m) => m[1])
  const options = (label: string) => {
    const field = html.slice(html.indexOf(`>${label}</label>`))
    return [...field.slice(0, field.indexOf('</select>')).matchAll(/<option value="([^"]*)"( selected="")?>/g)].map((m) => m[1] + (m[2] ? '*' : ''))
  }
  return { html, labels, options }
}

describe('the Export video form', () => {
  it('asks three things of a title with no dub: file type, how the subtitles go in, and the language', () => {
    const { labels, options, html } = form()
    expect(labels).toEqual(['File type', 'Subtitles', 'Language'])
    expect(options('File type')).toEqual(['mp4*', 'mkv'])
    expect(options('Language')).toEqual(['en*', 'zh', 'both'])
    expect(html).not.toContain('re-encodes')
  })

  it('warns that burning in takes a while, and offers one language for it', () => {
    const { labels, options, html } = form({ subtitles: 'burned', field: 'both', container: 'mkv' })
    expect(html).toContain('Burning in re-encodes the video and takes a while.')
    expect(options('Language')).toEqual(['en*', 'zh'])
    expect(labels).not.toContain('Subtitle format')
  })

  it('offers ASS only for a track in an MKV', () => {
    expect(form().labels).not.toContain('Subtitle format')
    expect(form({ container: 'mkv', subtitle_format: 'ass' }).options('Subtitle format')).toEqual(['srt', 'ass*'])
  })

  it('offers the dub only to a title that has one, and which sound plays first only with both in the file', () => {
    const dubbed = { hasDub: true }
    expect(form({ dub: 'add' }).labels).not.toContain('Dub track')
    expect(form({}, dubbed).labels).toEqual(['File type', 'Subtitles', 'Language', 'Dub track'])
    expect(form({ dub: 'replace' }, dubbed).labels).not.toContain('Plays first')
    expect(form({ dub: 'add', default_audio: 'dub' }, dubbed).options('Plays first')).toEqual(['original', 'dub*'])
  })

  it('names what it still needs instead of offering a start that would fail', () => {
    const start = (html: string) => /<button[^>]*>Start video export<\/button>/.exec(html)![0]
    expect(start(form().html)).not.toContain('disabled')
    const blocked = form({}, { reason: 'ffmpeg is not installed.' }).html
    expect(start(blocked)).toContain('disabled')
    expect(blocked).toContain('<p class="muted" id="export-blocked-export_video">ffmpeg is not installed.</p>')
  })
})
