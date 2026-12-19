import { useContext, useEffect, useRef, useState } from 'react'

import { getUsage } from '../../api/usage'
import { useFeatures } from '../../hooks/useFeatures'
import { useDeveloperMode } from '../../hooks/developerMode'
import { usePersistedState } from '../../hooks/usePersistedState'
import { ErrorBanner } from '../../components/ErrorBanner'
import { FlatPaneContext } from '../../components/flatPane'
import { Section } from '../../components/Section'
import { VIEW_MODE_PREF, asViewMode } from '../../nav/viewMode'
import type { UsageOverview, UsageRow } from '../../types/diagnostics'
import { neverOpened, pageLabel, rowText } from './usageFormat'

function Rows({ title, rows, testId, empty }: { title: string; rows: UsageRow[]; testId: string; empty: string }) {
  return (
    <>
      <h3>{title}</h3>
      {rows.length === 0 ? (
        <p className="muted">{empty}</p>
      ) : (
        <ul className="diag-rows" data-testid={testId}>
          {rows.map((r) => (
            <li key={r.name}><strong>{pageLabel(r.name)}</strong>: <span className="muted">{rowText(r)}</span></li>
          ))}
        </ul>
      )}
    </>
  )
}

/** "Feature use": how often each page, job, AI feature and setting was used, kept only on this PC. Read once when shown. */
export function UsageSection({ openSignal }: { openSignal?: number }) {
  const showing = useContext(FlatPaneContext)?.showing ?? true
  const [data, setData] = useState<UsageOverview | null>(null)
  const [error, setError] = useState<unknown>(null)
  const started = useRef(false)
  const developerMode = useDeveloperMode(true)
  const features = useFeatures()
  const [storedMode] = usePersistedState<string>(VIEW_MODE_PREF, '')

  useEffect(() => {
    // Once, the first time the pane is on screen; a ref so starting the read does not re-run this effect.
    if (!showing || started.current) return
    started.current = true
    getUsage().then(setData, setError)
  }, [showing])

  const never = data ? neverOpened(data, { developerMode, features, simple: asViewMode(storedMode) === 'simple' }) : []
  return (
    <Section title="Feature use" storageKey="diagnostics.usage" defaultOpen openSignal={openSignal}>
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
      {!data ? (
        !error && <p className="muted">Loading…</p>
      ) : (
        <>
          <p className="muted" data-testid="usage-since">
            {data.since ? `Counting since ${data.since}.` : 'Nothing counted yet.'} These counts stay on this PC: they are not in
            backups, logs, reports or the Assistant, and nothing is kept per person. Settings counts include changes made by imports and model re-checks, not only on the Settings page.
          </p>
          <Rows title="Pages and stages opened" rows={data.pages} testId="usage-pages" empty="No page opens counted yet." />
          <h3>Never opened since {data.since ?? 'counting began'}</h3>
          <ul className="diag-rows" data-testid="usage-never">
            {never.map((n) => (
              <li key={n.name}>{pageLabel(n.name)}{n.reason && <span className="muted"> ({n.reason})</span>}</li>
            ))}
          </ul>
          <Rows title="Jobs you started" rows={data.jobs_manual} testId="usage-jobs-manual" empty="No finished jobs." />
          <Rows title="Jobs Baihe started itself" rows={data.jobs_automatic} testId="usage-jobs-auto" empty="No finished jobs." />
          <Rows title="AI features" rows={data.ai} testId="usage-ai" empty="No paid AI calls." />
          <Rows title="Settings changed" rows={data.settings} testId="usage-settings" empty="No settings changed." />
        </>
      )}
    </Section>
  )
}
