/* The lettering effects of the selected text box: a shadow, a one-colour gradient (light to dark) and a stretch across the box. Part of the editor panel. */
import type { Draft } from './editorState'

interface Props {
  draft: Draft
  setDraft: (patch: Partial<Draft>) => void
}

const STRETCH_HINT = 'Sets how wide or tall the letters are drawn. They keep their size while the box has room and shrink, in proportion, only as far as the box needs. Empty or 1 leaves them as drawn.'

export function LetteringEffects({ draft, setDraft }: Props) {
  return (
    <fieldset className="ce-effects">
      <legend>Effects</legend>
      <div className="ce-row">
        <label className="ce-check">
          <input type="checkbox" checked={draft.shadow} onChange={(e) => setDraft({ shadow: e.target.checked })} />
          <span>Shadow</span>
        </label>
        <label className="ce-check">
          <input
            type="checkbox"
            checked={draft.gradient !== null}
            onChange={(e) => setDraft({ gradient: e.target.checked ? '#b3261e' : null })}
          />
          <span>Gradient</span>
        </label>
        {draft.gradient !== null && (
          <input
            type="color"
            aria-label="Gradient colour"
            value={draft.gradient}
            onChange={(e) => setDraft({ gradient: e.target.value })}
          />
        )}
      </div>
      <div className="ce-row">
        <label className="ce-field ce-size">
          <span>Stretch wide</span>
          <input
            title={STRETCH_HINT}
            type="number"
            inputMode="decimal"
            min={0.5}
            max={2.5}
            step={0.1}
            placeholder="1"
            value={draft.stretchX}
            onChange={(e) => setDraft({ stretchX: e.target.value })}
          />
        </label>
        <label className="ce-field ce-size">
          <span>Stretch tall</span>
          <input
            title={STRETCH_HINT}
            type="number"
            inputMode="decimal"
            min={0.5}
            max={2.5}
            step={0.1}
            placeholder="1"
            value={draft.stretchY}
            onChange={(e) => setDraft({ stretchY: e.target.value })}
          />
        </label>
      </div>
    </fieldset>
  )
}
