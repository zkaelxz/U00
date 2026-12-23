import { useState } from 'react'

import { setSourcesProxy } from '../../api/sources'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { buttonClass } from '../../components/uiClasses'
import type { SourcesSettings } from '../../types/sources'
import { ManageCard } from './ManageCard'
import { proxyProblem } from './sourcesSettings'

type Props = {
  settings: SourcesSettings
  onSaved: (s: SourcesSettings) => void
}

const HELP =
  'Source requests go through this HTTP(S) proxy when set, except steps that open the page in a browser, which connect directly. A sign-in in the address (user:password@) is kept in the keys file (.env) like the engine keys, so saving one needs the same allow-saving-keys switch; the library keeps the address alone. The address is never shown again once saved.'

/** The source proxy (PC only). Write-only: the page only knows whether one is set. */
export function ProxyForm({ settings, onSaved }: Props) {
  const [value, setValue] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [note, setNote] = useState('')
  const [errorCount, setErrorCount] = useState(0)
  const problem = proxyProblem(value)

  async function save(url: string) {
    setError(null)
    setNote('')
    setBusy(true)
    try {
      const next = await setSourcesProxy(url)
      setValue('')
      setNote(next.proxy_configured ? 'Proxy saved.' : 'Proxy cleared.')
      onSaved(next)
    } catch (e) {
      setError(e)
      setErrorCount((n) => n + 1)
    } finally {
      setBusy(false)
    }
  }

  return (
    <ManageCard tab="network" card="proxy" title="Proxy" summary={settings.proxy_configured ? 'set' : 'none'} openSignal={errorCount}>
    <div className="sources-proxy" data-testid="sources-proxy">
      <Field label={`Proxy (${settings.proxy_configured ? 'set' : 'none'})`} help={HELP} error={problem ?? undefined}>
        <input
          type="url"
          inputMode="url"
          autoComplete="off"
          spellCheck={false}
          placeholder={settings.proxy_configured ? 'Type a new address to replace it' : 'http://127.0.0.1:8080'}
          value={value}
          maxLength={500}
          onChange={(e) => {
            setNote('')
            setValue(e.target.value)
          }}
        />
      </Field>
      <div className="actions">
        <button type="button" className={buttonClass('secondary')} disabled={busy || !value.trim() || !!problem} onClick={() => save(value.trim())}>
          {busy ? 'Saving…' : 'Save proxy'}
        </button>
        {settings.proxy_configured && (
          <button type="button" className={buttonClass('ghost')} disabled={busy} onClick={() => save('')}>
            Clear proxy
          </button>
        )}
        <span className="muted" aria-live="polite">
          {note}
        </span>
      </div>
      <ErrorBanner error={error} onDismiss={() => setError(null)} describe={{ pcOnly: true, serverText: true }} />
    </div>
    </ManageCard>
  )
}
