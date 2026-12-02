import { Badge } from '../../components/Badge'
import { Section } from '../../components/Section'
import { buttonClass } from '../../components/uiClasses'
import { useReadiness } from '../../hooks/useReadiness'
import { capFirst } from '../../labels'
import type { DiagnosticsSetupChecks, GpuStatus } from '../../types/diagnostics'
import { setupRows, setupSummary } from './diagnosticsAdmin'

/**
 * "Setup": every check (Python, ffmpeg with libass, JS runtime, GPU, app
 * files, library folder) as a row with an OK/Problem badge, problems first.
 * The fixes (browser support, Deno) are cards above it in the Setup pane.
 */
export function SetupSection({ checks, gpu, openSignal, checking, onRecheck }: {
  checks: DiagnosticsSetupChecks
  gpu: GpuStatus | null
  openSignal: number
  checking: boolean
  onRecheck: () => void
}) {
  const { readiness } = useReadiness()
  const noNvidia = readiness?.gpu_found === false
  const rows = setupRows(checks, gpu, noNvidia)
  const sorted = [...rows.filter((r) => r.problem), ...rows.filter((r) => !r.problem)]
  return (
    <Section key={gpu ? 'gpu' : 'no-gpu'} title="Setup" storageKey="diagnostics.setup" summary={setupSummary(rows)} defaultOpen openSignal={openSignal}>
      <div className="actions">
        <button type="button" className={buttonClass('secondary', 'sm')} aria-label="Check again" title={checking ? 'Checking…' : 'Check again'}
          aria-busy={checking} disabled={checking} onClick={onRecheck}>
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M20 12a8 8 0 1 1-2.3-5.7M20 4v5h-5" />
          </svg>
        </button>
      </div>
      <ul data-testid="setup-rows" className="setup-list" aria-label="Setup checks">
        {sorted.map((r) => (
          <li key={r.key} className={r.problem ? 'problem' : undefined}>
            <span className="setup-name">{r.label}</span>
            <span className="setup-value">{capFirst(r.value)}</span>
            <Badge tone={r.problem ? 'warn' : r.unknown ? 'neutral' : 'ok'}>{r.problem ? 'Problem' : r.unknown ? 'Unknown' : 'OK'}</Badge>
          </li>
        ))}
      </ul>
      {noNvidia && <p className="muted" data-testid="setup-no-gpu">No NVIDIA GPU: transcription runs on the CPU</p>}
      {checks.warnings?.map((w) => <p key={w} className="warn" data-testid="setup-warning">{w}</p>)}
    </Section>
  )
}
