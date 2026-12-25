// Jobs > Quick read > Quick read cache: what finished Quick read pages take on this PC, cleared at once or by age.
import { useState } from 'react'

import { clearQuickReadCache, getQuickReadCache } from '../../api/quickReadCache'
import { Card } from '../../components/Card'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { buttonClass } from '../../components/uiClasses'
import { useLoad } from '../../hooks/useLoad'
import { plural } from '../../labels'
import { cacheLine } from './quickReadCacheModel'

export function QuickReadCacheCard() {
  const [reload, setReload] = useState(0)
  const state = useLoad(getQuickReadCache, reload)
  const [days, setDays] = useState('7')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [note, setNote] = useState('')
  const wholeDays = /^\d{1,4}$/.test(days) ? Number(days) : null
  const clear = (olderThan: number | null) => {
    setBusy(true)
    setError(null)
    clearQuickReadCache(olderThan).then(
      (r) => { setBusy(false); setNote(`Cleared ${plural(r.cleared_pages, 'page')}.`); setReload((n) => n + 1) },
      (e: unknown) => { setBusy(false); setError(e) },
    )
  }
  return (
    <Card title="Quick read cache">
      <p className="muted">
        Finished Quick read pages are kept on this PC for up to 14 days so a chapter you open again shows at once.
        Saved titles and what Quick read learned about a title's names are not touched.
      </p>
      <ErrorBanner error={state.error} />
      {!state.data && !state.error && <p className="muted">Loading…</p>}
      {state.data && <p>{cacheLine(state.data)}</p>}
      <div className="row">
        <button type="button" className={buttonClass('secondary')} disabled={busy} onClick={() => clear(null)}>
          Clear now
        </button>
      </div>
      <Field label="Clear pages older than (days)">
        <input type="number" min={0} max={3650} value={days} disabled={busy} onChange={(e) => setDays(e.target.value)} />
      </Field>
      <div className="row">
        <button type="button" className={buttonClass('secondary')} disabled={busy || wholeDays === null}
          onClick={() => wholeDays !== null && clear(wholeDays)}>
          Clear older pages
        </button>
      </div>
      {note && <p className="muted">{note}</p>}
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
    </Card>
  )
}
