import { useEffect, useState } from 'react'

import { getGpuTorch } from '../../api/diagnostics'
import { withTimeout } from '../../api/client'
import { Badge } from '../../components/Badge'
import { ConfirmButton } from '../../components/ConfirmButton'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Section } from '../../components/Section'
import { useHolds } from '../../hooks/useHolds'
import { usePcOnly } from '../../hooks/usePcOnly'
import { useReadiness } from '../../hooks/useReadiness'
import type { DiagnosticsGpuTorchStatus, DiagnosticsSetupChecks } from '../../types/diagnostics'
import { NeedsInstall } from '../readiness/NeedsInstall'
import { useNeedInstall } from '../readiness/useNeedInstall'
import { hardwareLines } from './hardwareLines'
import { InstallProgress } from './InstallProgress'
import { recommendedRows, recommendedSummary } from '../readiness/recommended'

const GPU_READ_TIMEOUT_MS = 30_000

/**
 * "Recommended installs": a get-started view for a fresh PC. The hardware that was found, then one row per
 * optional piece with Ready or Missing, why you would want it, its size and the way to install it. The
 * installs are the ones the rest of Diagnostics already has; nothing here installs by itself.
 */
export function RecommendedInstalls({ setup, setupFailed = false, onRetry, openSignal }: {
  setup: DiagnosticsSetupChecks | null; setupFailed?: boolean; onRetry?: () => void; openSignal?: number
}) {
  const { readiness } = useReadiness()
  const [gpu, setGpu] = useState<DiagnosticsGpuTorchStatus | null>(null)
  const [gpuFailed, setGpuFailed] = useState(false)
  const [gpuTry, setGpuTry] = useState(0)
  useEffect(() => {
    let live = true
    getGpuTorch(withTimeout(GPU_READ_TIMEOUT_MS)).then((g) => live && setGpu(g), () => live && setGpuFailed(true))
    return () => { live = false }
  }, [gpuTry])
  const rows = readiness ? recommendedRows(readiness) : null
  const admin = useHolds('admin.diagnostics')
  const atPc = usePcOnly() !== 'remote'
  const install = useNeedInstall()
  // Only what this card can install in place; a token, a separate program or the Tesseract binary stays a manual step.
  const installable = (rows ?? []).flatMap((r) => r.needs)
    .filter((n) => n.action === 'install_gpu_torch' || n.action === 'install_whisper' || (n.action === 'diagnostics' && n.packages.length > 0))
  return (
    <Section title="Recommended installs" storageKey="diagnostics.recommended" openSignal={openSignal}
      summary={rows ? recommendedSummary(rows) : 'Checking…'}>
      <div className="diag-stack" data-testid="recommended-installs">
        <ul className="diag-rows" aria-label="Hardware found">
          {hardwareLines(setup, gpu, { setup: setupFailed, gpu: gpuFailed }).map((h) => (
            <li key={h.label} data-testid={`hardware-${h.label}`}>
              <strong>{h.label}</strong> <Badge tone={h.ok ? 'ok' : 'warn'}>{h.ok ? 'Found' : 'Missing'}</Badge> <span className="muted">{h.value}</span>
            </li>
          ))}
        </ul>
        {(setupFailed || gpuFailed) && (
          <p className="muted" role="status">
            Some checks did not answer.{' '}
            <button type="button" className="link" onClick={() => { onRetry?.(); setGpuFailed(false); setGpuTry((n) => n + 1) }}>Retry</button>
          </p>
        )}
        {!rows && <p className="muted">Checking what is installed…</p>}
        {rows && (
          <ul className="preflight-rows" aria-label="Recommended installs">
            {rows.map((r) => (
              <li key={r.id} className="preflight-row" data-testid={`recommended-${r.id}`}>
                <strong className="preflight-label">{r.label}</strong>
                <span className="preflight-state">
                  <Badge tone={r.ready ? 'ok' : r.required ? 'warn' : 'info'}>{r.ready ? 'Ready' : 'Missing'}</Badge>{' '}
                  {r.required ? 'Required' : 'Optional'}
                </span>
                <div className="preflight-action">
                  <p className="muted">{r.why} Size: {r.size}.</p>
                  {r.needs.map((n) => <NeedsInstall key={n.id} need={n} />)}
                </div>
              </li>
            ))}
          </ul>
        )}
        {admin && atPc && installable.length > 0 && <p className="muted">Install all adds every Missing item above that can be installed from here.</p>}
        {admin && atPc && installable.length > 0 && (
          <div className="actions">
            <ConfirmButton name="everything missing" verb="install" tone="primary" label="Install all…" confirmLabel="Confirm install all"
              busy={!!install.busy} disabled={!!install.blocked} onConfirm={() => void install.installAll(installable)} />
          </div>
        )}
        {install.busy && (install.busy.job
          ? <InstallProgress job={install.busy.job} name={install.busy.name} />
          : <p className="muted" role="status">Starting the install…</p>)}
        {install.note && <p className="muted" role="status">{install.note}</p>}
        <ErrorBanner error={install.failure} describe={{ pcOnly: true, serverText: true }} onDismiss={() => install.setFailure(null)} />
        {install.planView}
      </div>
    </Section>
  )
}
