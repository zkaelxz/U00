import { useEffect, useState } from 'react'

import { followRotatingSite, updateSourcesSettings } from '../../api/sources'
import { Badge } from '../../components/Badge'
import { ErrorBanner } from '../../components/ErrorBanner'
import { buttonClass } from '../../components/uiClasses'
import type { ExtensionSite, SourcesSettings } from '../../types/sources'

/** Sites only the browser extension reads: each address opens the site, and a rotating one can be edited. */
export function ExtensionOnlySites({
  sites,
  followed,
  onSettings,
}: {
  sites: ExtensionSite[]
  followed?: SourcesSettings['blacktoon_followed']
  onSettings?: (s: SourcesSettings) => void
}) {
  const [editing, setEditing] = useState<string | null>(null)
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [copied, setCopied] = useState('')

  const hasRotating = sites.some((x) => x.rotating)
  // The PC looks for a moved address at most once a day; a failed look changes nothing, so it is not shown.
  useEffect(() => {
    if (!hasRotating || !onSettings) return
    followRotatingSite().then((next) => onSettings(next), () => undefined)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasRotating])

  if (sites.length === 0) return null

  async function copy(host: string) {
    try {
      await navigator.clipboard.writeText(`https://${host}/`)
      setCopied(host)
    } catch {
      setCopied('')
    }
  }

  async function save(value = draft.trim()) {
    setBusy(true)
    setError(null)
    try {
      const next = await updateSourcesSettings({ blacktoon_host: value })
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
      {followed && onSettings && (
        <p className="muted" data-testid="blacktoon-followed">
          The Blacktoon address changed by itself to <code>{followed.host}</code> (it was <code>{followed.previous}</code>).{' '}
          <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy} onClick={() => save(followed.host)}>
            Keep
          </button>{' '}
          <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy} onClick={() => save(followed.previous)}>
            Undo
          </button>
        </p>
      )}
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
                <button type="button" className={buttonClass('primary', 'sm')} disabled={busy} onClick={() => save()}>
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
