import { useState } from 'react'

import { updateSourcesSettings } from '../../api/sources'
import { Badge } from '../../components/Badge'
import { ErrorBanner } from '../../components/ErrorBanner'
import { buttonClass } from '../../components/uiClasses'
import type { ExtensionSite, SourcesSettings } from '../../types/sources'

/** Sites only the browser extension reads: each address opens the site, and a rotating one can be edited. */
export function ExtensionOnlySites({ sites, onSettings }: { sites: ExtensionSite[]; onSettings?: (s: SourcesSettings) => void }) {
  const [editing, setEditing] = useState<string | null>(null)
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [copied, setCopied] = useState('')

  if (sites.length === 0) return null

  async function copy(host: string) {
    try {
      await navigator.clipboard.writeText(`https://${host}/`)
      setCopied(host)
    } catch {
      setCopied('')
    }
  }

  async function save() {
    setBusy(true)
    setError(null)
    try {
      const next = await updateSourcesSettings({ blacktoon_host: draft.trim() })
      setEditing(null)
      onSettings?.(next)
    } catch (e) {
      setError(e)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="sources-subsection" role="group" aria-label="Browser extension only sites" data-testid="extension-only-addresses">
      <h2 className="subhead">Browser extension only</h2>
      <p className="muted">
        Baihe does not fetch these itself. The extension reads them in your own browser, at whatever address the site uses now.
      </p>
      <ErrorBanner error={error} onDismiss={() => setError(null)} describe={{ pcOnly: true, serverText: true }} />
      <ul className="sources-rows">
        {sites.map((x) => (
          <li key={x.host}>
            <span>
              {x.name} ·{' '}
              <a href={`https://${x.host}/`} target="_blank" rel="noopener noreferrer">
                <code>{x.host}</code>
              </a>
            </span>
            <button type="button" className={buttonClass('secondary', 'sm')} aria-label={`Copy link to ${x.name}`} onClick={() => copy(x.host)}>
              {copied === x.host ? 'Copied' : 'Copy link'}
            </button>
            {x.rotating && editing !== x.host && onSettings && (
              <button
                type="button"
                className={buttonClass('secondary', 'sm')}
                onClick={() => {
                  setDraft(x.host)
                  setEditing(x.host)
                }}
              >
                Change address
              </button>
            )}
            <Badge tone="neutral">Extension only</Badge>
            {editing === x.host && (
              <span className="actions">
                <input
                  aria-label={`${x.name} address`}
                  spellCheck={false}
                  autoComplete="off"
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                />
                <button type="button" className={buttonClass('primary', 'sm')} disabled={busy} onClick={save}>
                  {busy ? 'Saving…' : 'Save'}
                </button>
                <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy} onClick={() => setEditing(null)}>
                  Cancel
                </button>
              </span>
            )}
          </li>
        ))}
      </ul>
    </div>
  )
}
