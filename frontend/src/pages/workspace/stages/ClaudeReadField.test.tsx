import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { advancedSummary } from '../sourceForm'
import { ClaudeReadField } from './ClaudeReadField'
import type { ConfigForm } from './transcribeConfigForm'

const render = (mode: string, backend: string) =>
  renderToStaticMarkup(
    <ClaudeReadField
      dramaId={7}
      mode={mode}
      cf={{ hardsub_ocr_backend: backend } as ConfigForm}
      config={null}
      duration={null}
      language="zh"
      onChange={() => {}}
    />,
  )

describe('the Claude read switch', () => {
  it('shows only for a title that reads burned-in subtitles, off unless chosen', () => {
    expect(render('whisper', 'auto')).toBe('')
    expect(render('hardsub_ocr', 'auto')).toContain('Read with Claude (paid)')
    expect(render('hardsub_ocr', 'auto')).toContain('aria-checked="false"')
    expect(render('hardsub_ocr', 'claude')).toContain('aria-checked="true"')
  })

  it('is named in the options summary without counting as a developer option', () => {
    const base = {
      beam_size: '5', min_silence_ms: '2000', min_pause_sec: '0.5', vad_threshold: '0.5', hallucination_silence_sec: '0',
      hardsub_interval_sec: '0.5', alignment_method: 'whisper_diff', asr_backend_choice: 'whisper', separation_backend: 'auto',
      sensitivity_preset: 'normal', hardsub_ocr_backend: 'claude', source_language: 'zh', prompt: '',
    }
    const summary = advancedSummary(base as Parameters<typeof advancedSummary>[0], false)
    expect(summary).toContain('Claude read')
    expect(summary).not.toContain('developer option')
  })
})
