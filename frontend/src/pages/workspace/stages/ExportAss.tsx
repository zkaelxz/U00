import { Field } from '../../../components/Field'
import { humanizeValue } from '../../../components/labels'
import { Section } from '../../../components/Section'
import { Toggle } from '../../../components/Toggle'
import type { AssStyleOptions } from '../../../types/export'
import { MAX_SPEAKER_COLORS, readingLanguage, resolveAssStyle, type AssForm } from '../exportForm'

interface Props {
  form: AssForm
  setForm: (f: AssForm) => void
  options: AssStyleOptions
  /** An export that uses this form has source-language text in it, which is what a reading line and karaoke are for. */
  sourceText: boolean
  /** The title has lines heard mostly in one ear (a stereo title). */
  earMarks?: boolean
  /** The title's source language, which picks pinyin or furigana for the reading row. */
  sourceLanguage?: string | null
}

// The style form is owned by ExportStage so the ASS file and the videos that use it share it.
export function ExportAss({ form, setForm, options, sourceText, earMarks = false, sourceLanguage = null }: Props) {
  const set = <K extends keyof AssForm>(k: K, v: AssForm[K]) => setForm({ ...form, [k]: v })
  const reading = sourceText ? readingLanguage(sourceLanguage) : null

  const align = (key: 'alignment' | 'sfxAlignment' | 'notesAlignment', label: string) => (
    <Field label={label}>
      <select value={form[key]} onChange={(e) => set(key, e.target.value)}>
        <option value="">Preset default</option>
        {Object.keys(options.alignments).map((a) => (
          <option key={a} value={a}>{humanizeValue(a)}</option>
        ))}
      </select>
    </Field>
  )
  const num = (key: 'size' | 'outlineWidth' | 'shadow', label: string, range: number[] | undefined) => (
    <Field label={label} help={range ? `From ${range[0]} to ${range[1]}. Blank uses the preset.` : undefined}>
      <input
        inputMode="numeric"
        value={form[key]}
        placeholder={range ? `${range[0]}-${range[1]}` : 'preset'}
        onChange={(e) => set(key, e.target.value)}
      />
    </Field>
  )
  const tri = (key: 'bold' | 'italic', label: string) => (
    <Field label={label}>
      <select value={form[key]} onChange={(e) => set(key, e.target.value as AssForm['bold'])}>
        <option value="">Preset default</option>
        <option value="yes">Yes</option>
        <option value="no">No</option>
      </select>
    </Field>
  )

  const look = resolveAssStyle(form, options)
  const summary = `${form.preset ? humanizeValue(form.preset) : 'Default'} · ${form.font || 'preset font'} · ${form.size ? `${form.size} pt` : 'preset size'}`
  return (
    <Section title="ASS style" summary={summary}>
      <p className="muted">Used for the ASS file, Burned-in video and Export video.</p>
      <div
        className={`ass-preview ass-preview-${look.alignment.split('-')[1] ?? 'center'}`}
        data-testid="ass-preview"
        role="img"
        aria-label="Approximate style preview"
        title="Approximate preview; the exported file may render slightly differently."
      >
        <span
          style={{
            fontFamily: `"${look.font}", sans-serif`,
            fontSize: `${look.size}px`,
            fontWeight: look.bold ? 700 : 400,
            fontStyle: look.italic ? 'italic' : 'normal',
            color: look.primary,
            WebkitTextStroke: look.outlineWidth ? `${look.outlineWidth / 2}px ${look.outline}` : undefined,
            textShadow: look.shadow ? `${look.shadow}px ${look.shadow}px 0 ${look.outline}` : undefined,
          }}
        >
          Sample subtitle line
        </span>
      </div>
      <div className="export-form">
        <Field label="Preset">
          <select value={form.preset} onChange={(e) => set('preset', e.target.value)}>
            {Object.keys(options.presets).map((p) => (
              <option key={p} value={p}>{humanizeValue(p)}</option>
            ))}
          </select>
        </Field>
        <div>
          <Field label="Font">
            <input list="ass-fonts" value={form.font} placeholder="Preset default" onChange={(e) => set('font', e.target.value)} />
          </Field>
          <datalist id="ass-fonts">
            {options.fonts.map((f) => <option key={f} value={f} />)}
          </datalist>
        </div>
        {num('size', 'Font size', options.size_range)}
        {num('outlineWidth', 'Outline width', options.outline_width_range)}
        {num('shadow', 'Shadow', options.shadow_range)}
        <Field label="Text colour" help="#RRGGBB. Blank uses the preset.">
          <input value={form.primary} placeholder="#RRGGBB" onChange={(e) => set('primary', e.target.value)} />
        </Field>
        <Field label="Outline colour" help="#RRGGBB. Blank uses the preset.">
          <input value={form.outline} placeholder="#RRGGBB" onChange={(e) => set('outline', e.target.value)} />
        </Field>
        {tri('bold', 'Bold')}
        {tri('italic', 'Italic')}
        {align('alignment', 'Position')}
        {align('sfxAlignment', 'Sound-effect position')}
        {align('notesAlignment', 'Notes position')}
      </div>
      <div className="setting-list">
        <Field label="Colour each speaker">
          <Toggle checked={form.perSpeakerColors} onChange={(v) => set('perSpeakerColors', v)} />
        </Field>
        {earMarks && (
          <Field label="Place one-ear lines left or right" help="Lines heard mostly in one ear go to the bottom left or right.">
            <Toggle checked={form.earPlacement} onChange={(v) => set('earPlacement', v)} />
          </Field>
        )}
        <Field label="Notes on own line">
          <Toggle
            checked={form.notesAsSeparateLine}
            disabled={!form.includeNotes}
            onChange={(v) => set('notesAsSeparateLine', v)}
          />
        </Field>
        {reading && (
          <Field label="Reading line" help={`${reading === 'ja' ? 'Kana' : 'Pinyin'} in smaller text above the original. Needs the Reader's word packages (Diagnostics).`}>
            <Toggle checked={form.readingLine} onChange={(v) => set('readingLine', v)} />
          </Field>
        )}
        {sourceText && (
          <Field label="Karaoke" help="Each word of the original fills in as it is spoken, from the word times Whisper kept. Lines without word times, or edited since, show as usual.">
            <Toggle checked={form.karaoke} onChange={(v) => set('karaoke', v)} />
          </Field>
        )}
      </div>
      {!form.includeNotes && (
        <p className="muted" data-testid="ass-notes-reason">Turn on Include notes under Advanced in Subtitle file to place notes.</p>
      )}
      <Field
        label="Speaker colours"
        help={
          form.perSpeakerColors
            ? `One "Name = #RRGGBB" per line, at most ${MAX_SPEAKER_COLORS}: a character's name, or a speaker label such as SPEAKER_00 for a speaker with no name. Speakers not listed keep the text colour.`
            : 'Turn on Colour each speaker to use these.'
        }
      >
        <textarea
          rows={3}
          value={form.speakerColors}
          disabled={!form.perSpeakerColors}
          onChange={(e) => set('speakerColors', e.target.value)}
        />
      </Field>
    </Section>
  )
}
