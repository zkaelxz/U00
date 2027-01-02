import { useState } from 'react'

import { api } from '../../api/client'
import { restartAndInstall } from '../../api/pendingInstall'
import { ErrorBanner } from '../../components/ErrorBanner'
import { useInterval } from '../../hooks/useInterval'
import { installState, rereadAfterRefusal } from './installPlan'

import { Badge } from '../../components/Badge'
import { buttonClass } from '../../components/uiClasses'
import type { PendingInstallPlan, PendingInstallQueued, PendingInstallStatus } from '../../types/pendingInstall'

export interface PlannedInstall {
  label: string
  keys: string[]
  plan: PendingInstallPlan
  // The installer as it ran before queuing existed: used when nothing is in use.
  // acceptedRisks: the needs_confirm lines the owner accepted (else empty).
  installNow: (acceptedRisks: string[]) => void
  // False for an update: the restart queue installs package keys, which for an installed package changes nothing.
  queueable?: boolean
  // How an update (not a plain install) is queued for the restart.
  queue?: (acceptRisk: boolean) => Promise<PendingInstallQueued>
}

const RESTART_HELP =
  'Close Baihe (the "Stop Baihe Studio" shortcut, or close its server window) and open it again. Nothing is closed for you.'

/** What would change, in plain words, and the buttons that start it. */
export function InstallPlanPanel({ planned, queueing = false, onQueue, onCancel }: {
  planned: PlannedInstall
  // The queue request is in flight: a second click would send it twice.
  queueing?: boolean
  onQueue: (acceptRisk: boolean) => void
  onCancel: () => void
}) {
  const { plan, label } = planned
  const [understood, setUnderstood] = useState(false)
  const refused = plan.blocked.length > 0
  const needsRisk = plan.needs_confirm.length > 0
  const gated = needsRisk && !understood
  const restart = plan.mode === 'restart'
  // Nothing to start now and no queue to put it in: the owner restarts first.
  const waitForRestart = restart && planned.queueable === false
  return (
    <div className="diag-stack" role="group" aria-label={`Before installing ${label}`} data-testid="install-plan">
      <h2 className="subhead">Before installing {label}</h2>
      {plan.summary.length > 0
        ? <ul aria-label="What will change">{plan.summary.map((l) => <li key={l}>{l}</li>)}</ul>
        : <p className="muted">No changes to other packages were found.</p>}
      {plan.note && <p className="muted" data-testid="install-plan-note">{plan.note}</p>}
      {plan.blocked.map((b) => <p key={b} className="error" role="alert">{b}</p>)}
      {needsRisk && !refused && (
        <>
          {plan.needs_confirm.map((n) => <p key={n} className="warn">{n}</p>)}
          <label>
            <input type="checkbox" checked={understood} onChange={(e) => setUnderstood(e.target.checked)} />{' '}
            I understand, install anyway
          </label>
        </>
      )}
      {restart && !refused && (
        <p data-testid="install-plan-restart">
          {waitForRestart ? `Restart Baihe, then try again before anything uses it. ${RESTART_HELP}` : `Installs when you restart Baihe. ${RESTART_HELP}`}
        </p>
      )}
      <div className="actions">
        {!refused && !waitForRestart && (
          <button type="button" className={buttonClass('primary', 'sm')} disabled={gated || (restart && queueing)}
            onClick={() => (restart ? onQueue(understood) : planned.installNow(understood ? plan.needs_confirm : []))}>
            {restart ? 'Install when I restart Baihe' : 'Install now'}
          </button>
        )}
        <button type="button" className={buttonClass('secondary', 'sm')} onClick={onCancel}>
          {refused || waitForRestart ? 'Close' : 'Cancel'}
        </button>
      </div>
    </div>
  )
}

const RESTART_POLL_MS = 3000
const RESTART_GIVE_UP_MS = 15 * 60 * 1000

/** "Restart and install now": names the jobs a restart would stop and asks before it does anything. */
export function RestartAndInstall({ status, onBack }: { status: PendingInstallStatus; onBack: () => void }) {
  const { restart } = status
  const [asking, setAsking] = useState(false)
  const [stopJobs, setStopJobs] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [waiting, setWaiting] = useState<{ since: number; sawDown: boolean } | null>(null)
  const [notBack, setNotBack] = useState(false)
  const jobs = restart.running_jobs
  const blockedByJobs = restart.other_jobs || (jobs.length > 0 && !stopJobs)

  useInterval(() => {
    if (!waiting) return
    api.health().then(
      () => { if (waiting.sawDown) { setWaiting(null); onBack() } },
      () => setWaiting((w) => (w ? { ...w, sawDown: true } : w)),
    )
    if (Date.now() - waiting.since > RESTART_GIVE_UP_MS) { setWaiting(null); setNotBack(true) }
  }, waiting ? RESTART_POLL_MS : null)

  const go = async () => {
    setBusy(true)
    setError(null)
    try {
      await restartAndInstall(stopJobs)
      setWaiting({ since: Date.now(), sawDown: false })
    } catch (e) {
      setError(e)
      rereadAfterRefusal(e, onBack)
    } finally {
      setBusy(false)
    }
  }

  if (waiting) {
    return <p role="status" data-testid="restart-install-waiting">
      Restarting Baihe and installing {status.packages.join(', ')}. This can take several minutes. This page reloads when Baihe is back.
    </p>
  }
  return (
    <div className="diag-stack" data-testid="restart-install">
      <ErrorBanner error={error} describe={{ pcOnly: true, serverText: true }} onDismiss={() => setError(null)} />
      {notBack && <p role="status">Baihe hasn't come back yet. Check the PC.</p>}
      {!restart.available && <p className="muted" data-testid="restart-install-reason">{restart.reason}</p>}
      {restart.available && !asking && (
        <div className="actions">
          <button type="button" className={buttonClass('primary', 'sm')} onClick={() => setAsking(true)}>
            Restart and install now…
          </button>
        </div>
      )}
      {restart.available && asking && (
        <div className="diag-stack" role="group" aria-label="Restart and install">
          <p>Baihe will close, install {status.packages.join(', ')}, and open again. The window reconnects by itself.</p>
          {restart.other_jobs && <p className="error" role="alert">A job is running in another Baihe process. Let it finish first.</p>}
          {jobs.length > 0 && (
            <>
              <p className="warn" role="alert">These jobs are running and a restart stops them: {jobs.join(', ')}.</p>
              <label>
                <input type="checkbox" checked={stopJobs} onChange={(e) => setStopJobs(e.target.checked)} />{' '}
                Stop these jobs and restart anyway
              </label>
            </>
          )}
          <div className="actions">
            <button type="button" className={buttonClass('primary', 'sm')} disabled={busy || blockedByJobs}
              onClick={() => void go()}>
              Confirm: restart and update
            </button>
            <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => setAsking(false)}>Cancel</button>
          </div>
        </div>
      )}
    </div>
  )
}

/** What the update helper's last automatic restart did, in plain words. */
function restartLine(r: NonNullable<PendingInstallStatus['last_restart']>): string {
  const away = `${r.downtime_seconds ?? 0} seconds`
  if (r.outcome === 'ok') return `Baihe restarted itself to install ${r.packages ?? 0} packages and was back after ${away}.`
  if (r.outcome === 'install_failed') {
    return `Baihe restarted itself, but the install did not work. ${r.restored ?? 0} earlier packages were put back${r.restore_failed ? `, ${r.restore_failed} could not be` : ''}. Baihe was back after ${away}; queue it again if you still want it.`
  }
  if (r.outcome === 'refused') return 'The queued install was not run, because it was not written by Baihe itself. It was removed; queue it again from Packages if you still want it.'
  if (r.outcome === 'stop_failed') return 'Baihe could not stop its service, so nothing was installed or changed. The queued install was removed; queue it again from Packages.'
  if (r.outcome === 'not_healthy') return `Baihe installed the packages but took longer than 5 minutes to answer again (${away}). Check Packages to see what was installed.`
  if (r.outcome === 'start_failed') return 'Baihe stopped to install packages but its service did not start again at first. Check Services in Windows: start BaiheStudio (then BaiheCaddy) by hand; run Setup only if it will not start.'
  return 'Baihe tried to restart itself to install packages but it did not finish cleanly, and the queued install was removed. Check Packages, run Setup again to repair, then queue it again.'
}

/** What is installed now for the packages that were queued, then Baihe's own answer. */
function checkLine(c: NonNullable<PendingInstallStatus['last_check']>): string {
  const versions = c.packages.map((p) => `${p.name} ${p.version ?? 'not installed'}`).join(', ')
  return `${versions}. ${c.text}`
}

/** The install state in one place: queued (with Cancel), installing, or how the newest install ended (with Dismiss). */
export function PendingInstallBanner({ status, onCancel, onDismiss, onRestarted, onRepair }: {
  status: PendingInstallStatus
  onCancel: () => void
  onDismiss: () => void
  onRestarted: () => void
  onRepair?: (packages: string[]) => void
}) {
  const state = installState(status)
  const result = status.result
  const showRestart = state.kind === 'failed' || state.kind === 'done' ? state.latest === 'restart' : false
  const showCheck = state.kind === 'failed' || state.kind === 'done' ? state.latest === 'check' : false
  const showResult = state.kind === 'installing' || ((state.kind === 'failed' || state.kind === 'done') && state.latest === 'result')
  return (
    <>
      {state.kind === 'queued' && (
        <div className="diag-stack" role="status" data-testid="pending-install">
          <p>
            <Badge tone="warn">pending install (restart)</Badge>{' '}
            {status.restart.automatic
              ? `${status.packages.join(', ')} will install by themselves: Baihe restarts once no job or Live session is running (a few minutes after you queued it).`
              : `${status.packages.join(', ')} will install when you restart Baihe.`}
            {/* The service's reason, shown below, says how it restarts: closing a window doesn't. */}
            {status.restart.service || status.restart.automatic ? '' : ` ${RESTART_HELP}`}
          </p>
          <div className="actions">
            <button type="button" className={buttonClass('secondary', 'sm')} onClick={onCancel}>
              Cancel install
            </button>
          </div>
          <RestartAndInstall status={status} onBack={onRestarted} />
        </div>
      )}
      {showRestart && status.last_restart && (
        <div className="diag-stack" data-testid="pending-install-last-restart-block">
          <p className={status.last_restart.outcome === 'ok' ? undefined : 'error'} role="status" data-testid="pending-install-last-restart">
            {restartLine(status.last_restart)}
          </p>
          <div className="actions">
            <button type="button" className={buttonClass('secondary', 'sm')} onClick={onDismiss}>Dismiss</button>
          </div>
        </div>
      )}
      {showCheck && status.last_check && (
        <div className="diag-stack" data-testid="pending-install-check-block">
          <p className={status.last_check.ok ? undefined : 'error'} role="status" data-testid="pending-install-check">
            Check install: {checkLine(status.last_check)}
          </p>
          <div className="actions">
            <button type="button" className={buttonClass('secondary', 'sm')} onClick={onDismiss}>Dismiss</button>
          </div>
        </div>
      )}
      {state.kind === 'installing' && !result && (
        <p role="status" data-testid="pending-install-running">An install is running. Baihe may go down for a few minutes while it finishes.</p>
      )}
      {status.problem && <p className="error" role="alert" data-testid="pending-install-problem">{status.problem}</p>}
      {showResult && result && (
        <div className="diag-stack" data-testid="pending-install-result" role={result.status === 'ok' ? 'status' : 'alert'}>
          <p className={result.status === 'ok' || result.status === 'running' ? undefined : 'error'}>{result.message}</p>
          {result.tail.length > 0 && result.status !== 'ok' && <pre className="diag-pre">{result.tail.join('\n')}</pre>}
          {result.status !== 'running' && (
            <div className="actions">
              {onRepair && result.restore_failed.length > 0 && status.packages.length === 0 && (
                <button type="button" className={buttonClass('primary', 'sm')} onClick={() => onRepair(result.restore_failed)}>
                  Reinstall these ({result.restore_failed.join(', ')})
                </button>
              )}
              <button type="button" className={buttonClass('secondary', 'sm')} onClick={onDismiss}>Dismiss</button>
            </div>
          )}
        </div>
      )}
    </>
  )
}
