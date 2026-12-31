import { useState } from 'react'

import { getHomeServices, setHomeServices } from '../../api/diagnostics'
import { Badge } from '../../components/Badge'
import { ErrorBanner } from '../../components/ErrorBanner'
import { buttonClass } from '../../components/uiClasses'
import { usePcOnly } from '../../hooks/usePcOnly'
import type { ResourceReadings } from '../../types/diagnostics'
import { heavyJobText, parseServices, servicesToText } from './homeStatusFormat'

/** The heavy-job line and the services listed for this PC, up or down (part of the Resources answer, so a
 *  phone sees it too). Editing the list, which shows ports, is PC only. */
export function HomeStatusBlock({ data, onSaved }: { data: ResourceReadings; onSaved: () => void }) {
  const [error, setError] = useState<unknown>(null)
  const [draft, setDraft] = useState<string | null>(null)
  const [bad, setBad] = useState('')
  const pc = usePcOnly()

  const edit = () => getHomeServices().then((r) => setDraft(servicesToText(r.services)), setError)

  const save = () => {
    const parsed = parseServices(draft ?? '')
    if ('bad' in parsed) { setBad(parsed.bad); return }
    setBad('')
    setHomeServices(parsed.services).then(() => { setDraft(null); setError(null); onSaved() }, setError)
  }

  return (
    <div data-testid="home-status">
      <h4>Heavy jobs and services</h4>
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
      <p data-testid="heavy-job"><strong>Heavy-job line</strong>: {heavyJobText(data)}</p>
      <ul className="diag-rows diag-stack" data-testid="home-services">
        {(data.services ?? []).map((s) => (
          <li key={s.name}>
            <strong>{s.name}</strong> <Badge tone={s.up ? 'ok' : 'bad'}>{s.up ? 'Up' : 'Down'}</Badge>
          </li>
        ))}
      </ul>
      {(data.services ?? []).length === 0 && draft === null && <p className="muted">No services listed yet.</p>}
      {pc === 'remote' ? null : draft === null ? (
        <button type="button" className={buttonClass('secondary', 'sm')} onClick={edit}>Edit services</button>
      ) : (
        <>
          <p className="muted">One per line as Name: port. Up means something answers on that port on this PC.</p>
          <textarea aria-label="Services" rows={5} value={draft} onChange={(e) => setDraft(e.target.value)} />
          {bad && <p role="alert">Not a "Name: port" line: {bad}</p>}
          <button type="button" className={buttonClass('primary', 'sm')} onClick={save}>Save</button>{' '}
          <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => { setDraft(null); setBad('') }}>Cancel</button>
        </>
      )}
    </div>
  )
}
