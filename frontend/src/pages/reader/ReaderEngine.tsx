import { Fragment } from 'react'

import { engineOffReason, engineShortName } from '../../api/translate'
import { Field } from '../../components/Field'
import { routeHref } from '../../router'
import type { TranslateEngine } from '../../types/translate'
import { AI_ENGINE_LABEL } from '../../helpText'
import { ChosenForYouNote } from '../../components/ChosenForYou'
import type { ChosenForYou } from '../../hooks/useChosenForYou'

const CHOSEN_TEXT = 'The AI engine is chosen for you.'

// The AI engine picker shared by Words and Story tools. The server treats an
// omitted engine as Claude (paid), so a request names the chosen one, unless
// the engine is chosen for the viewer (engine null), when the server picks.
export function EnginePicker({ engines, off = [], engine, chosen, onChange }: {
  engines: TranslateEngine[]
  // Engines that cannot run yet: shown switched off with the reason, so nobody wonders where Ollama went.
  off?: TranslateEngine[]
  engine: string | null
  chosen: ChosenForYou
  onChange: (name: string) => void
}) {
  if (engine === null) return <ChosenForYouNote text={CHOSEN_TEXT} chosen={chosen} testId="reader-engine-chosen" />
  if (engines.length === 0) {
    return (
      <>
        <p className="muted">
          No AI engine is set up. Add a key in <a href={routeHref({ name: 'settings' })}>Settings</a> or run Ollama.
        </p>
        <OffEngineHelp off={off} />
      </>
    )
  }
  return (
    <>
    <Field label={AI_ENGINE_LABEL} help="Ollama (hosted Gemma) is open to every account. Other paid engines need an account that may use them.">
      <select value={engine} onChange={(e) => onChange(e.target.value)}>
        {engines.map((e) => (
          <option key={e.name} value={e.name}>
            {engineShortName(e)} {e.free ? '(free)' : '(paid)'}
          </option>
        ))}
        {off.map((e) => (
          <option key={e.name} value={e.name} disabled>
            {engineShortName(e)} ({engineOffReason(e)})
          </option>
        ))}
      </select>
    </Field>
    <OffEngineHelp off={off} />
    </>
  )
}

// Why the switched-off engines are off, with the way to fix it.
export function OffEngineHelp({ off }: { off: TranslateEngine[] }) {
  if (off.length === 0) return null
  const needsPackage = off.some((e) => e.package_installed === false)
  const needsKey = off.some((e) => e.package_installed !== false && e.name !== 'ollama' && e.name !== 'openai_compatible')
  const needsServer = off.some((e) => e.name === 'openai_compatible')
  const needsOllama = off.some((e) => e.package_installed !== false && e.name === 'ollama')
  const fixes = [
    needsPackage && <a key="package" href={routeHref({ name: 'diagnostics', card: 'packages' })}>Install in Diagnostics</a>,
    needsKey && <a key="key" href={routeHref({ name: 'settings' })}>Add a key in Settings</a>,
    needsServer && <a key="server" href={routeHref({ name: 'settings', card: 'openai-compatible' })}>Set up a server in Settings</a>,
    needsOllama && 'Start Ollama on this PC.',
  ].filter(Boolean)
  return (
    <p className="muted" data-testid="engines-off">
      {off.map((e) => `${engineShortName(e)} (${engineOffReason(e)})`).join(', ')} can't be used yet.{' '}
      {fixes.map((fix, i) => <Fragment key={i}>{i > 0 && ' · '}{fix}</Fragment>)}
    </p>
  )
}

// Where Story tools renders its picker, so other Sections can jump to it.
export const ENGINE_PICKER_ID = 'reader-engine-picker'

// Open the Story tools Section (a <details>) and focus its engine picker.
function focusPicker() {
  const box = document.getElementById(ENGINE_PICKER_ID)
  if (!box) return
  const details = box.closest('details')
  if (details && !details.open) details.open = true
  // Wait a frame: a <details> that was just opened is not laid out yet, so it cannot be scrolled to or focused.
  requestAnimationFrame(() => {
    const select = box.querySelector('select')
    select?.scrollIntoView({ block: 'center' })
    select?.focus()
  })
}

// One muted line for Sections that use the Story tools engine: "Uses Ollama · Change".
export function EngineLine({ engines, engine }: { engines: TranslateEngine[]; engine: string | null }) {
  if (engine === null) return <p className="muted reader-engine-line">{CHOSEN_TEXT}</p>
  const current = engines.find((e) => e.name === engine)
  return (
    <p className="muted reader-engine-line">
      {current ? `Uses ${engineShortName(current)}` : 'No AI engine set up'}
      {' · '}
      <button type="button" className="link" onClick={focusPicker}>
        Change
      </button>
    </p>
  )
}
