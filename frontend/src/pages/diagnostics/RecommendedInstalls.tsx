import { useId } from 'react'

import { Badge } from '../../components/Badge'
import { ConfirmButton } from '../../components/ConfirmButton'
import { ErrorBanner } from '../../components/ErrorBanner'
import { HelpTip } from '../../components/HelpTip'
import { Section } from '../../components/Section'
import { useHolds } from '../../hooks/useHolds'
import { usePcOnly } from '../../hooks/usePcOnly'
import { useReadiness } from '../../hooks/useReadiness'
import { NeedsInstall } from '../readiness/NeedsInstall'
import { useNeedInstall } from '../readiness/useNeedInstall'
import { InstallProgress } from './InstallProgress'
import { recommendedRows, recommendedSummary } from '../readiness/recommended'

/**
 * "Recommended installs": a get-started view for a fresh PC. One row per
 * optional piece with Ready or Missing, why you would want it, its size and the way to install it. The
 * installs are the ones the rest of Diagnostics already has; nothing here installs by itself.
 */
export function RecommendedInstalls({ openSignal }: { openSignal?: number }) {
  const { readiness } = useReadiness()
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
        {!rows && <p className="muted">Checking what is installed…</p>}
        {rows && (
          <ul className="preflight-rows" aria-label="Recommended installs">
            {[...rows.filter((r) => !r.ready), ...rows.filter((r) => r.ready)].map((r) => <PreflightRow key={r.id} row={r} />)}
          </ul>
        )}
        {readiness && !readiness.gpu_found && <p className="muted" data-testid="setup-no-gpu">No NVIDIA GPU: transcription runs on the CPU</p>}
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

type Row = NonNullable<ReturnType<typeof recommendedRows>>[number]

// A ready row is one line with its explanation behind an (i); a missing row keeps the sentence and its install.
function PreflightRow({ row: r }: { row: Row }) {
  const tipId = useId()
  return (
    <li className={r.ready ? 'preflight-row preflight-row-ready' : 'preflight-row'} data-testid={`recommended-${r.id}`}>
      <strong className="preflight-label">{r.label}</strong>
      <span className="preflight-state">
        <Badge tone={r.ready ? 'ok' : r.required ? 'warn' : 'info'}>{r.ready ? 'Ready' : 'Missing'}</Badge>{' '}
        {r.required ? 'Required' : 'Optional'}
      </span>
      {r.ready ? (
        <div className="preflight-action">
          <HelpTip label={r.label} id={tipId}>{r.why} Size: {r.size}.</HelpTip>
        </div>
      ) : (
        <div className="preflight-action">
          <p className="muted">{r.why} Size: {r.size}.</p>
          {r.needs.map((n) => <NeedsInstall key={n.id} need={n} />)}
        </div>
      )}
    </li>
  )
}
