/* The side panel for the selected text box: its fields (the original is fixable) and the Delete box, Apply, Translate again and Read again actions. */
import { Field } from '../../components/Field'
import { buttonClass } from '../../components/uiClasses'
import { MAX_REGION_TEXT_CHARS } from '../../types/scanlate'
import { draftValid, type Draft } from './editorState'
import { LetteringEffects } from './LetteringEffects'

// Values the server's font_category accepts (scanlate_render.FONT_CATEGORIES); shown as stored.
const FONTS = ['regular', 'bold', 'handwritten']
// Every kind the server accepts (scanlate_regions.REGION_KINDS), and what it is called here.
const KINDS: Record<string, string> = {
  bubble: 'Speech', thought: 'Thought', narration: 'Narration box', sfx: 'Sound effect', sign: 'Sign', caption: 'Art text',
}
const SWATCHES = ['#111111', '#ffffff', '#b3261e']

interface Props {
  number: number
  draft: Draft
  // The English was made for another kind than the one chosen now.
  kindChanged: boolean
  busy: boolean
  // Translate again needs jobs.start (the redo starts a render); Read again too.
  canRedo: boolean
  setDraft: (patch: Partial<Draft>) => void
  onDelete: () => void
  onApply: () => void
  onTranslate: () => void
  onRead: () => void
}

export function EditorPanel({ number, draft, kindChanged, busy, canRedo, setDraft, onDelete, onApply, onTranslate, onRead }: Props) {
  return (
    <aside className="ce-panel" aria-label={`Text box ${number}`}>
      <h2 className="ce-panel-title">{`Text box ${number}`}</h2>
      <label className="ce-field">
        <span>English</span>
        <textarea
          rows={3}
          maxLength={MAX_REGION_TEXT_CHARS}
          value={draft.text}
          onChange={(e) => setDraft({ text: e.target.value })}
        />
      </label>
      <label className="ce-field">
        <span>Original</span>
        <textarea
          rows={2}
          maxLength={MAX_REGION_TEXT_CHARS}
          value={draft.source}
          onChange={(e) => setDraft({ source: e.target.value })}
        />
      </label>
      {canRedo && (
        <div className="ce-row">
          <button type="button" className={buttonClass()} disabled={busy || !draftValid(draft)} onClick={onTranslate}>
            Translate again
          </button>
          <button type="button" className={buttonClass()} disabled={busy || !draftValid(draft)} onClick={onRead}>
            Read again
          </button>
        </div>
      )}
      {canRedo && kindChanged && <p className="ce-status" role="status">Kind changed. Translate again to use it.</p>}
      <div className="ce-row">
        <label className="ce-field">
          <span>Font</span>
          <select value={draft.fontCategory} onChange={(e) => setDraft({ fontCategory: e.target.value })}>
            {(FONTS.includes(draft.fontCategory) ? FONTS : [draft.fontCategory, ...FONTS]).map((f) => (
              <option key={f} value={f}>
                {f}
              </option>
            ))}
          </select>
        </label>
        <Field label="Kind" help="Lock the box to keep this kind through a full re-read.">
          <select value={draft.kind} onChange={(e) => setDraft({ kind: e.target.value })}>
            {Object.entries(draft.kind in KINDS ? KINDS : { [draft.kind]: draft.kind, ...KINDS }).map(([kind, name]) => (
              <option key={kind} value={kind}>
                {name}
              </option>
            ))}
          </select>
        </Field>
        <label className="ce-field ce-size">
          <span>Size</span>
          <input type="number" inputMode="numeric" min={6} max={200} value={draft.size} onChange={(e) => setDraft({ size: e.target.value })} />
        </label>
      </div>
      <div className="ce-field">
        <span id="ce-colour">Colour</span>
        <div className="ce-swatches" role="group" aria-labelledby="ce-colour">
          {SWATCHES.map((c) => (
            <button
              key={c}
              type="button"
              className="ce-swatch"
              style={{ background: c }}
              aria-label={c}
              aria-pressed={draft.color?.toLowerCase() === c}
              onClick={() => setDraft({ color: c })}
            />
          ))}
        </div>
      </div>
      <div className="ce-row">
        <label className="ce-field">
          <span>Align</span>
          <select value={draft.align ?? ''} onChange={(e) => setDraft({ align: e.target.value || null })}>
            <option value="">auto</option>
            <option value="left">left</option>
            <option value="center">centre</option>
            <option value="right">right</option>
          </select>
        </label>
        <label className="ce-field">
          <span>Outline</span>
          <select value={draft.outline ?? ''} onChange={(e) => setDraft({ outline: e.target.value || null })}>
            <option value="">auto</option>
            <option value="on">on</option>
            <option value="off">off</option>
          </select>
        </label>
        <label className="ce-field ce-size">
          <span>Line spacing</span>
          <input
            type="number"
            inputMode="decimal"
            min={0.7}
            max={1.6}
            step={0.1}
            placeholder="auto"
            value={draft.spacing}
            onChange={(e) => setDraft({ spacing: e.target.value })}
          />
        </label>
        <label className="ce-field ce-size">
          <span>Tilt (degrees)</span>
          <input
            title="Positive runs down to the right. Empty keeps the angle read from the original. Level lettering is used if the turned text would not fit the balloon."
            disabled={draft.kind === 'caption'}
            type="number"
            inputMode="decimal"
            min={-45}
            max={45}
            step={1}
            placeholder="auto"
            value={draft.tilt}
            onChange={(e) => setDraft({ tilt: e.target.value })}
          />
        </label>
      </div>
      <LetteringEffects draft={draft} setDraft={setDraft} />
      <label className="ce-field ce-lock">
        <input type="checkbox" checked={draft.locked} onChange={(e) => setDraft({ locked: e.target.checked })} />
        <span>Lock: Redo keeps this box as it is</span>
      </label>
      <label className="ce-field ce-lock">
        <input type="checkbox" checked={draft.skip} onChange={(e) => setDraft({ skip: e.target.checked })} />
        <span>Leave as drawn: no text is put on this box</span>
      </label>
      <div className="ce-row ce-apply">
        <button type="button" className={buttonClass()} disabled={busy} onClick={() => onDelete()}>
          Delete box
        </button>
        <button
          type="button"
          className={buttonClass('primary')}
          disabled={busy || !draftValid(draft)}
          onClick={onApply}
        >
          Apply
        </button>
      </div>
    </aside>
  )
}
