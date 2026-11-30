/* The two fields every start needs, on a phone-sized card: the stream link with a Paste button, and the language as one tap among a few. */
import { useState } from 'react'

import { AUTO_LANGUAGE } from '../../api/live'
import { Field } from '../../components/Field'
import { buttonClass } from '../../components/uiClasses'

type StreamLinkProps = { value: string; maxLength: number; disabled: boolean; onChange: (v: string) => void }

export function StreamLinkField({ value, maxLength, disabled, onChange }: StreamLinkProps) {
  const [pasteFailed, setPasteFailed] = useState(false)
  // Reading the clipboard needs a secure page and the viewer's permission; without either the button is not offered.
  const canPaste = typeof navigator !== 'undefined' && typeof navigator.clipboard?.readText === 'function'
  const paste = async () => {
    setPasteFailed(false)
    try {
      const text = (await navigator.clipboard.readText()).trim()
      if (text) onChange(text.slice(0, maxLength))
      else setPasteFailed(true)
    } catch {
      setPasteFailed(true)
    }
  }
  return (
    <Field label="Stream link" help="A live stream or video page (YouTube, Bilibili, …) that yt-dlp can open. At the PC, a signed-in stream uses the cookies saved in Settings; from another device it doesn't work.">
      <LinkInput value={value} maxLength={maxLength} disabled={disabled} onChange={onChange}
        onPaste={canPaste ? () => void paste() : undefined} pasteFailed={pasteFailed} />
    </Field>
  )
}

type LanguageProps = {
  value: string; options: { code: string; label: string }[]; disabled: boolean; onChange: (code: string) => void
  /** The languages ticked for auto (fewer than two means all of them). */
  ticked: readonly string[]; onTick: (codes: string[]) => void
}

export function LanguagePicker({ value, options, disabled, onChange, ticked, onTick }: LanguageProps) {
  const all = [...options, { code: AUTO_LANGUAGE, label: 'Auto' }]
  const active = ticked.length >= 2 ? ticked : options.map((l) => l.code)
  const toggle = (code: string) => {
    const next = active.includes(code) ? active.filter((c) => c !== code) : [...active, code]
    // Auto follows a change between languages: with one left there is nothing to follow.
    if (next.length >= 2) onTick(options.map((l) => l.code).filter((c) => next.includes(c)))
  }
  return (
    <Field label="Language">
      <div>
      <div className="live-langs" role="radiogroup" aria-label="Language">
        {all.map((l) => (
          <button key={l.code} type="button" role="radio" aria-checked={value === l.code} disabled={disabled}
            className={buttonClass(value === l.code ? 'primary' : 'secondary')} onClick={() => onChange(l.code)}>
            {l.label}
          </button>
        ))}
      </div>
      {value === AUTO_LANGUAGE && (
        <div className="live-langs" role="group" aria-label="Languages to listen for">
          {options.map((l) => (
            <label key={l.code}>
              <input type="checkbox" checked={active.includes(l.code)} disabled={disabled} onChange={() => toggle(l.code)} /> {l.label}
            </label>
          ))}
        </div>
      )}
      </div>
    </Field>
  )
}

type LinkInputProps = StreamLinkProps & { onPaste?: () => void; pasteFailed: boolean; id?: string; 'aria-describedby'?: string; 'aria-invalid'?: boolean }

// Field hands its id and aria props to its one child; they belong on the input, not on the wrapper.
function LinkInput({ value, maxLength, disabled, onChange, onPaste, pasteFailed, id, 'aria-describedby': describedBy, 'aria-invalid': invalid }: LinkInputProps) {
  return (
    <div className="live-link-field">
      <div className="live-link-row">
        <input id={id} aria-describedby={describedBy} aria-invalid={invalid} type="url" inputMode="url" autoComplete="off" spellCheck={false}
          maxLength={maxLength} placeholder="https://www.youtube.com/watch?v=…" value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)} />
        {onPaste && <button type="button" className={buttonClass('secondary')} disabled={disabled} onClick={onPaste}>Paste</button>}
      </div>
      {pasteFailed && <p className="muted" role="status">Nothing to paste. Copy the stream link first, and allow pasting if asked.</p>}
    </div>
  )
}
