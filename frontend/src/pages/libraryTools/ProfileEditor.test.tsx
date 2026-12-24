import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { LibraryPreset } from '../../types/library'
import { ProfileEditor, type ProfileEditorData } from './ProfileEditor'
import { emptyProfile, fromPreset } from './profileForm'

const data: ProfileEditorData = {
  engines: [
    { name: 'claude', label: 'Claude', free: false, models: ['claude-a'], key_configured: true, model_labels: {}, cloud_models: [], package_installed: true, price_unknown: false },
    { name: 'deepseek', label: 'DeepSeek', free: false, models: null, key_configured: true, model_labels: {}, cloud_models: [], package_installed: true, price_unknown: false },
  ],
  style_presets: [{ key: 'audio_drama', label: 'Audio drama' }],
  fields: [
    { key: 'whisper_size', label: 'Whisper model', group: 'transcribe', type: 'choice', choices: ['small'] },
    { key: 'beam_size', label: 'Beam size', group: 'transcribe', type: 'int', min: 1, max: 10 },
  ],
}
const noop = () => undefined

describe('ProfileEditor', () => {
  it('offers translation and transcription options, never the English variant or a glossary', () => {
    const html = renderToStaticMarkup(
      <ProfileEditor data={data} initial={emptyProfile('claude', 'audio_drama')} existing={null} onSaved={noop} onCancel={noop} />,
    )
    expect(html).toContain('aria-label="New profile"')
    for (const label of ['Engine', 'Model', 'Style', 'Cost cap per job', 'Whisper model', 'Beam size']) {
      expect(html).toContain(label)
    }
    expect(html).not.toMatch(/Reflect|Think harder/)
    expect(html).not.toMatch(/English variant<|Glossary<|Locale/i)
    // The source language exists only to feed One-click translate; it is never applied to a title.
    const labels = [...html.matchAll(/>Source language<\/label>/g)]
    expect(labels).toHaveLength(1)
    expect(html.indexOf('One-click translate')).toBeGreaterThan(-1)
    expect(labels[0].index).toBeGreaterThan(html.indexOf('One-click translate'))
    expect(html).toContain('Save profile')
  })

  it('edits an existing profile in place', () => {
    const p = { id: 4, name: 'Mine', translation_engine: 'claude', engine_model: null, style_preset: null, locale: null } as LibraryPreset
    const html = renderToStaticMarkup(
      <ProfileEditor data={data} initial={fromPreset(p, 'audio_drama')} existing={p} onSaved={noop} onCancel={noop} />,
    )
    expect(html).toContain('aria-label="Edit profile Mine"')
    expect(html).toContain('Save changes')
    expect(html).toContain('value="Mine"')
  })
})
