import { useState } from 'react'

import { updateSourcesSettings } from '../../api/sources'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { buttonClass } from '../../components/uiClasses'
import type { SourcesSettings } from '../../types/sources'
import { ManageCard } from './ManageCard'

const HELP =
  'From a phone or another device, links import only from the sites listed under Sites, plus the ones here. At this PC any site works. One site per line, such as example.com; its subdomains count too.'

const hostsText = (s: SourcesSettings) => s.import_allowed_hosts.join('\n')

/** The extra sites links may be imported from away from the PC (PC only). */
export function AwaySitesForm({ settings, onSaved }: { settings: SourcesSettings; onSaved: (s: SourcesSettings) => void }) {
  const [value, setValue] = useState(() => hostsText(settings))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [note, setNote] = useState('')
  const count = settings.import_allowed_hosts.length

  async function save() {
    setError(null)
    setNote('')
    setBusy(true)
    try {
      const hosts = value.split(/[\s,]+/).filter(Boolean)
      const next = await updateSourcesSettings({ import_allowed_hosts: hosts })
      setValue(hostsText(next))
      setNote('Saved.')
      onSaved(next)
    } catch (e) {
      setError(e)
    } finally {
      setBusy(false)
    }
  }

  return (
    <ManageCard tab="network" card="away-sites" title="Sites allowed from away" summary={count ? String(count) : 'none'}>
      <div data-testid="sources-away-sites">
        <Field label="Extra sites" help={HELP}>
          <textarea
            rows={4}
            spellCheck={false}
            autoComplete="off"
            placeholder="example.com"
            value={value}
            onChange={(e) => {
              setNote('')
              setValue(e.target.value)
            }}
          />
        </Field>
        <div className="actions">
          <button type="button" className={buttonClass('secondary')} disabled={busy || value === hostsText(settings)} onClick={save}>
            {busy ? 'Saving…' : 'Save sites'}
          </button>
          <span className="muted" aria-live="polite">
            {note}
          </span>
        </div>
        <ErrorBanner error={error} onDismiss={() => setError(null)} describe={{ pcOnly: true, serverText: true }} />
      </div>
    </ManageCard>
  )
}
