import { useEffect, useState } from 'react'

import { getHomeStatus, setHomeServices } from '../../api/diagnostics'
import { Badge } from '../../components/Badge'
import { ErrorBanner } from '../../components/ErrorBanner'
import { buttonClass } from '../../components/uiClasses'
import { usePcOnly } from '../../hooks/usePcOnly'
import type { HomeStatus } from '../../types/diagnostics'
import { heavyJobText, parseServices, servicesToText } from './homeStatusFormat'

const REFRESH_MS = 30_000

/** The heavy-job line and the services listed for this PC, up or down. Saving the list is PC only. */
export function HomeStatusBlock() {
  const [data, setData] = useState<HomeStatus | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [draft, setDraft] = useState<string | null>(null)
  const [bad, setBad] = useState('')
  const pc = usePcOnly()

  useEffect(() => {
    if (pc === 'remote') return undefined
    let live = true
    const load = () => getHomeStatus().then((r) => { if (live) { setData(r); setError(null) } },
      (e) => { if (live) setError(e) })
    load()
    const timer = window.setInterval(load, REFRESH_MS)
    return () => { live = false; window.clearInterval(timer) }
  }, [pc])

  const save = () => {
    const parsed = parseServices(draft ?? '')
    if ('bad' in parsed) { setBad(parsed.bad); return }
    setBad('')
    setHomeServices(parsed.services).then((r) => { setData(r); setDraft(null); setError(null) }, setError)
  }

  if (pc === 'remote') return null
  return (
    <div data-testid="home-status">
      <h4>Heavy jobs and services</h4>
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
      {(data || draft !== null || error != null) && (
        <>
          {data && <p data-testid="heavy-job"><strong>Heavy-job line</strong>: {heavyJobText(data)}</p>}
          <ul className="diag-rows diag-stack" data-testid="home-services">
            {(data?.services ?? []).map((s) => (
              <li key={`${s.name}:${s.port}`}>
                <strong>{s.name}</strong> <Badge tone={s.up ? 'ok' : 'bad'}>{s.up ? 'Up' : 'Down'}</Badge>
              </li>
            ))}
          </ul>
          {data && data.services.length === 0 && draft === null && <p className="muted">No services listed yet.</p>}
          {draft === null ? (
            <button type="button" className={buttonClass('secondary', 'sm')}
              onClick={() => setDraft(servicesToText(data?.services ?? []))}>Edit services</button>
          ) : (
            <>
              <p className="muted">One per line as Name: port. Up means something answers on that port on this PC.</p>
              <textarea aria-label="Services" rows={5} value={draft} onChange={(e) => setDraft(e.target.value)} />
              {bad && <p role="alert">Not a "Name: port" line: {bad}</p>}
              <button type="button" className={buttonClass('primary', 'sm')} onClick={save}>Save</button>{' '}
              <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => { setDraft(null); setBad('') }}>Cancel</button>
            </>
          )}
        </>
      )}
    </div>
  )
}
