/*
 * Settings > App updates: the installed version, "Check for updates",
 * "Download" (checked against the release's SHA-256 and, when this copy has
 * a release key, its signature) and "Install and
 * restart…" behind a confirm, which opens the installer's own Setup. When the
 * release only changes the app folder, "Update app only" downloads the signed
 * app zip and swaps it in (installer/app_swap.py), going back on failure. Nothing
 * downloads or installs without a click; the once-a-day check is off by
 * default. PC only: away from the PC the Card shows the "Run this on the
 * main PC." note, and nothing is fetched until /api/meta has said "local".
 */
import { useCallback, useEffect, useState } from 'react'

import {
  applyAppUpdate, checkForUpdates, downloadAppUpdate, downloadUpdate, getUpdateStatus, installUpdate, setUpdateAutoCheck,
  setUpdatePrereleases,
  setUpdateServiceAutoApply,
} from '../../api/update'
import { Card } from '../../components/Card'
import { ConfirmButton } from '../../components/ConfirmButton'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { Toggle } from '../../components/Toggle'
import { buttonClass } from '../../components/uiClasses'
import { usePcOnly, usePcPendingNote } from '../../hooks/usePcOnly'
import type { UpdateStatus } from '../../types/update'
import { useCardAttention } from './settingsAttention'
import {
  APP_APPLY_NOTE, APP_RESTARTING_LINE, BACKING_UP_LINE, AUTO_CHECK_HELP, CUSTOM_SOURCE_NOTE, PRERELEASES_HELP, SERVICE_AUTO_APPLY_HELP, HASH_NOTE, INSTALL_NOTE, SMARTSCREEN_NOTE,
  appApplyTarget, appDownloadLine, appUpdateLine, canDownload, canDownloadApp, checkLine,
  downloadLine, installTarget, isDownloading, rollbackBackupLine, signatureLine, versionLine,
} from './updateModel'
import { useInterval } from '../../hooks/useInterval'

const TITLE = 'App updates'
const SERVER = { pcOnly: true, serverText: true, conflictAsTitle: true } as const
const POLL_MS = 1000

export function AppUpdatesCard() {
  const pc = usePcOnly()
  const pending = usePcPendingNote(pc)
  if (pending) {
    return (
      <Card title={TITLE} aria-label={TITLE}>
        <p className="muted">{pending}</p>
      </Card>
    )
  }
  return <AppUpdatesControls />
}

function AppUpdatesControls() {
  const [status, setStatus] = useState<UpdateStatus | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)
  const [launched, setLaunched] = useState<string | null>(null)
  const [restarting, setRestarting] = useState(false)
  // The update started its own backup and goes ahead by itself; which kind decides what follows.
  const [afterBackup, setAfterBackup] = useState<{ kind: 'app' | 'setup'; version: string } | null>(null)

  const run = useCallback(async (action: () => Promise<UpdateStatus>) => {
    setBusy(true)
    setError(null)
    try {
      setStatus(await action())
    } catch (e) {
      setError(e)
    } finally {
      setBusy(false)
    }
  }, [])

  useEffect(() => {
    getUpdateStatus().then(setStatus, setError)
  }, [])

  useCardAttention('updates', status?.installed && status.update_available ? 1 : 0)
  const downloading = status != null && isDownloading(status)
  useInterval(() => {
    // A later good poll means the failure was transient; leaving it would sit beside a progressing download.
    getUpdateStatus().then((s) => { setStatus(s); setError(null) }, setError)
  }, downloading ? POLL_MS : null)

  // Once the backup is done the server updates by itself: the status says so, or the server is already gone.
  useInterval(() => {
    const waiting = afterBackup
    if (!waiting) return
    getUpdateStatus().then(
      (s) => {
        setStatus(s)
        if (s.app_backup_stage) return
        setAfterBackup(null)
        if (s.app_backup_error) return
        if (waiting.kind === 'app') setRestarting(true)
        else setLaunched(`version ${waiting.version}`)
      },
      () => { setAfterBackup(null); setRestarting(true) },
    )
  }, afterBackup ? POLL_MS : null)

  async function install() {
    setBusy(true)
    setError(null)
    try {
      const r = await installUpdate()
      if (r.backing_up) {
        setAfterBackup({ kind: 'setup', version: r.version })
        return
      }
      setLaunched(`${r.installer_name}, version ${r.version}`)
    } catch (e) {
      setError(e)
      // A refused install may have dropped the verified download.
      getUpdateStatus().then(setStatus, () => undefined)
    } finally {
      setBusy(false)
    }
  }

  async function applyApp() {
    setBusy(true)
    setError(null)
    try {
      const r = await applyAppUpdate()
      if (r.backing_up) {
        setAfterBackup({ kind: 'app', version: r.version })
        return
      }
      setRestarting(true)
    } catch (e) {
      setError(e)
      getUpdateStatus().then(setStatus, () => undefined)
    } finally {
      setBusy(false)
    }
  }

  // A git copy updates through Update Baihe; this card is for releases.
  if (status && !status.installed) return null
  const progress = status ? downloadLine(status) : null
  const appLine = status ? appUpdateLine(status) : null
  const appProgress = status ? appDownloadLine(status) : null
  return (
    <Card title={TITLE} meta={status ? versionLine(status) : undefined} aria-label={TITLE}>
      <ErrorBanner error={error} describe={SERVER} onDismiss={() => setError(null)} />
      {!status ? (
        !error && <p className="muted">Loading…</p>
      ) : (
        <div className="settings-form">
          {status.custom_source && <p className="muted" data-testid="update-custom-source">{CUSTOM_SOURCE_NOTE}</p>}
          <p data-testid="update-check-line">{checkLine(status)}</p>
          <div className="settings-actions">
            <button type="button" className={buttonClass('secondary')} disabled={busy || downloading}
              onClick={() => run(checkForUpdates)}>
              Check for updates
            </button>
            {canDownload(status) && (
              <button type="button" className={buttonClass('primary')} disabled={busy}
                onClick={() => run(downloadUpdate)}>
                Download
              </button>
            )}
            {status.can_install && (
              <ConfirmButton name={installTarget(status)} label="Install and restart…"
                confirmLabel={`Open Setup for ${installTarget(status)}`} verb="install" tone="primary" busy={busy || !!afterBackup}
                onConfirm={() => void install()} />
            )}
          </div>
          {progress && <p role="status" data-testid="update-download-line">{progress}</p>}
          {status.app_last_result && (
            <p role="status" data-testid="update-app-result">{status.app_last_result}</p>
          )}
          {status.app_rollback_library_changed && (
            <p data-testid="update-app-rollback-backup">
              {rollbackBackupLine(status.app_rollback_backup_at)}
              {status.app_rollback_backup_at && (
                <>{' '}<a href="#/library-tools?tab=backup">Open Backup</a></>
              )}
            </p>
          )}
          {appLine && <p data-testid="update-app-line">{appLine}</p>}
          {(canDownloadApp(status) || status.can_apply_app) && !restarting && (
            <div className="settings-actions">
              {canDownloadApp(status) && (
                <button type="button" className={buttonClass('primary')} disabled={busy}
                  onClick={() => run(downloadAppUpdate)}>
                  Download app update
                </button>
              )}
              {status.can_apply_app && (
                <ConfirmButton name={appApplyTarget(status)} label="Update app only…"
                  confirmLabel={`Update the app to ${appApplyTarget(status)} and restart`} verb="update to"
                  tone="primary" busy={busy || !!afterBackup} onConfirm={() => void applyApp()} />
              )}
            </div>
          )}
          {afterBackup && <p role="status" data-testid="update-backing-up">{BACKING_UP_LINE}</p>}
          {status.app_backup_error && !afterBackup && (
            <p role="alert" data-testid="update-backup-error">{status.app_backup_error}</p>
          )}
          {appProgress && <p role="status" data-testid="update-app-download-line">{appProgress}</p>}
          {restarting && <p role="status" data-testid="update-app-restarting">{APP_RESTARTING_LINE}</p>}
          {status.can_apply_app && !restarting && <p className="muted">{APP_APPLY_NOTE}</p>}
          {status.installed && <p className="muted" data-testid="update-signature-line">{signatureLine(status)}</p>}
          {launched && (
            <p role="status">Setup is open ({launched}). {INSTALL_NOTE}</p>
          )}
          {status.update_available && status.notes && (
            <details>
              <summary>What's new in {status.latest}</summary>
              <pre className="result">{status.notes}</pre>
            </details>
          )}
          {status.installed && (
            <>
              <p className="muted">{INSTALL_NOTE}</p>
              <p className="muted">{SMARTSCREEN_NOTE}</p>
              <p className="muted">{HASH_NOTE}</p>
            </>
          )}
          <div className="setting-list">
            <Field label="Check once a day for updates" help={AUTO_CHECK_HELP}>
              <Toggle checked={status.auto_check} disabled={busy}
                onChange={(next) => run(() => setUpdateAutoCheck(next))} />
            </Field>
            {(status.app_update_by_service || status.app_update_here) && (
              <Field label="Install app updates automatically" help={SERVICE_AUTO_APPLY_HELP}>
                <Toggle checked={status.app_auto_apply} disabled={busy}
                  onChange={(next) => run(() => setUpdateServiceAutoApply(next))} />
              </Field>
            )}
            <Field label="Include pre-releases" help={PRERELEASES_HELP}>
              <Toggle checked={status.include_prereleases} disabled={busy}
                onChange={(next) => run(() => setUpdatePrereleases(next))} />
            </Field>
          </div>
        </div>
      )}
    </Card>
  )
}
