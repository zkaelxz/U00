import { useEffect, useState } from 'react'

import { listAdminUsers } from '../../api/adminUsers'
import {
  checkBackup, cleanStorage, restoreBackup, scanStorage, startBackup, startExport, startUserBackup,
} from '../../api/libraryAdmin'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { Toggle } from '../../components/Toggle'
import { TypedConfirm } from '../../components/TypedConfirm'
import { useJobs } from '../../hooks/useJobs'
import type { AdminUser } from '../../types/adminUsers'
import {
  ADMIN_JOB_IDS, STORAGE_PRESETS, type LibraryRestoreCheck, type LibraryRestoreDone, type LibraryStorageScan,
  type StoragePreset,
} from '../../types/libraryAdmin'
import { describeBackupFile, describeLibraryBeside, describeLibraryRestore, libraryRestoreNotes } from '../backupsFormat'
import '../backups.css'
import { AdminJobLine } from './AdminJobLine'
import { ORIGINALS_HELP, ORIGINALS_LABEL, anyJobActive, describeClean, describeScan, formatDecimalBytes } from './libraryAdmin'
import { useAdminJob, type AdminJob } from './useAdminJob'
import { useCancellableEffect } from '../../hooks/useCancellableEffect'
import { buttonClass } from '../../components/uiClasses'

const SERVER = { pcOnly: true, serverText: true } as const

export function ExportBlock({ exportable, job }: { exportable: number; job: AdminJob }) {
  const [withOriginals, setWithOriginals] = useState(false)
  return (
    <div className="admin-block">
      <div className="actions">
        <button type="button" disabled={!exportable || job.active} onClick={() => void job.start(() => startExport(undefined, undefined, withOriginals))}>
          Export all translated ({exportable})
        </button>
        <label className="muted" title={ORIGINALS_HELP}>
          <Toggle checked={withOriginals} onChange={setWithOriginals} />{' '}
          {ORIGINALS_LABEL}
        </label>
      </div>
      {!exportable && (
        <p className="muted">Still needed: a translated title. <a href="#/library">Pick one in the Library</a> and translate it.</p>
      )}
      <AdminJobLine job={job} busyText="Exporting…" artifact="export" />
      <ErrorBanner error={job.startError} describe={SERVER} />
    </div>
  )
}

export function BackupBlock() {
  const full = useAdminJob(ADMIN_JOB_IDS.backup, 'backup')
  const database = useAdminJob(ADMIN_JOB_IDS.database, 'database')
  return (
    <div className="admin-block">
      <div className="actions">
        <button type="button" disabled={full.active} onClick={() => void full.start(() => startBackup(false))}>
          Back up library
        </button>
        <button type="button" disabled={database.active} onClick={() => void database.start(() => startBackup(true))}>
          Database only
        </button>
      </div>
      <p className="muted">Database only is fast and small: it has all text, with each novel's own text, but no audio, video or pages. API keys, members' own keys and sign-in sessions are never included, nor are site sign-ins: enter the keys again after a restore.</p>
      <AdminJobLine job={full} busyText="Backing up…" artifact="backup" />
      <ErrorBanner error={full.startError} describe={SERVER} />
      <AdminJobLine job={database} busyText="Backing up the database…" artifact="database" />
      <ErrorBanner error={database.startError} describe={SERVER} />
    </div>
  )
}

/** Backup of just one person's dramas and series, for moving to their own install. */
export function UserBackup() {
  const job = useAdminJob(ADMIN_JOB_IDS.userBackup, 'user_backup')
  const [users, setUsers] = useState<AdminUser[]>([])
  const [owner, setOwner] = useState('')

  useCancellableEffect((cancelled) => {
    // No user list (auth off, or not allowed): only the PC's own items.
    listAdminUsers().then((r) => !cancelled() && setUsers(r.users), () => undefined)
  }, [])

  return (
    <div className="admin-block">
      <Field
        label="Whose items"
        help="Only these titles and series, with their media. No other person's items and no sign-in data. Restore it only into an empty library, such as a new install; to add its titles to a library that has others, use Saved automatic copies > From a backup file."
      >
        <select value={owner} onChange={(e) => setOwner(e.target.value)}>
          <option value="">Items owned at this PC</option>
          {users.map((u) => (
            <option key={u.id} value={String(u.id)}>{u.display_name || u.email}</option>
          ))}
        </select>
      </Field>
      <div className="actions">
        <button
          type="button"
          disabled={job.active}
          onClick={() => void job.start(() => startUserBackup(owner ? Number(owner) : null))}
        >
          Back up just these items
        </button>
      </div>
      <AdminJobLine job={job} busyText="Backing up…" artifact="user_backup" />
      <ErrorBanner error={job.startError} describe={SERVER} />
    </div>
  )
}

/** Replace the whole library with a backup file: read the file first, so the confirm can say what it holds. */
export function RestoreBlock() {
  const [file, setFile] = useState<File | null>(null)
  const [inputKey, setInputKey] = useState(0)
  const [check, setCheck] = useState<LibraryRestoreCheck | null>(null)
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState<LibraryRestoreDone | null>(null)
  const [error, setError] = useState<unknown>(null)

  // Reads the shared jobs list, refreshed when a file is picked, so the list is not stale when Restore is offered.
  const { jobs, reload: reloadJobs } = useJobs()
  useEffect(() => {
    if (file) reloadJobs()
  }, [file, reloadJobs])
  const jobsBusy = !!file && !done && anyJobActive(jobs ?? [])

  const pick = (f: File | null) => {
    setFile(f)
    setCheck(null)
    setError(null)
    if (!f) return
    setBusy(true)
    checkBackup(f).then(
      (c) => {
        setBusy(false)
        setCheck(c)
      },
      (e: unknown) => {
        setBusy(false)
        setError(e)
      },
    )
  }

  const restore = () => {
    if (!file) return
    setBusy(true)
    setError(null)
    restoreBackup(file).then(
      (r) => {
        setBusy(false)
        setDone(r)
        setFile(null)
      },
      (e: unknown) => {
        setBusy(false)
        setError(e)
      },
    )
  }

  const cancel = () => {
    pick(null)
    setInputKey((k) => k + 1)
  }

  return (
    <div className="admin-block">
      {done ? (
        <div className="actions" role="status">
          <span>{describeLibraryRestore(done)}</span>
          <button type="button" className={buttonClass('primary')} onClick={() => window.location.reload()}>
            Reload
          </button>
        </div>
      ) : (
        <>
          <Field
            label="Backup file"
            help="A .zip made by Back up library, or the .db file Database only makes. Nothing changes until you confirm."
          >
            <input
              key={inputKey}
              type="file"
              accept=".zip,.db"
              disabled={busy}
              onChange={(e) => pick(e.target.files?.[0] ?? null)}
            />
          </Field>
          {check && (
            <dl data-testid="restore-check">
              <div>
                <dt>This backup</dt>
                <dd>{describeBackupFile(check)}</dd>
              </div>
              <div>
                <dt>This library</dt>
                <dd>{describeLibraryBeside(check)}</dd>
              </div>
            </dl>
          )}
          {check?.refusal && <p className="error" role="alert">{check.refusal}</p>}
          {check && !check.refusal && (
            <TypedConfirm
              word="RESTORE"
              exact
              autoFocus
              action="Restore"
              busy={busy}
              blocked={jobsBusy && !busy ? 'Wait for the running job to finish.' : null}
              onConfirm={restore}
              onCancel={cancel}
            >
              <ul className="restore-notes">
                {libraryRestoreNotes(check).map((n) => <li key={n}>{n}</li>)}
              </ul>
            </TypedConfirm>
          )}
          {busy && (
            <p className="muted" role="status">
              {check ? 'Uploading and restoring… keep this tab open.' : 'Reading the file…'}
            </p>
          )}
          <ErrorBanner error={error} describe={SERVER} />
        </>
      )}
    </div>
  )
}

export function CleanupBlock() {
  const [preset, setPreset] = useState<StoragePreset>('balanced')
  const [scan, setScan] = useState<LibraryStorageScan | null>(null)
  const [cleaning, setCleaning] = useState(false)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<string | null>(null)
  // Scan is admin.library (default copy); Clean up is PC-only.
  const [scanError, setScanError] = useState<unknown>(null)
  const [error, setError] = useState<unknown>(null)

  const runScan = () => {
    setBusy(true)
    setScanError(null)
    setError(null)
    setResult(null)
    scanStorage(preset).then(
      (s) => {
        setBusy(false)
        setScan(s)
      },
      (e: unknown) => {
        setBusy(false)
        setScanError(e)
      },
    )
  }

  const clean = () => {
    setBusy(true)
    setError(null)
    cleanStorage(preset).then(
      (r) => {
        setBusy(false)
        setCleaning(false)
        setScan(null)
        setResult(describeClean(r))
      },
      (e: unknown) => {
        setBusy(false)
        setError(e)
      },
    )
  }

  return (
    <div className="admin-block">
      <div className="field-row preset-row">
        <Field label="Cleanup preset" help="Scan is a dry run: nothing is removed until Clean up.">
          <select
            value={preset}
            onChange={(e) => {
              setPreset(e.target.value as StoragePreset)
              setScan(null)
              setCleaning(false)
            }}
          >
            {STORAGE_PRESETS.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </Field>
      </div>
      <div className="actions">
        <button type="button" disabled={busy} onClick={runScan}>Scan</button>
        <button type="button" className={buttonClass('danger')} disabled={busy || !scan} onClick={() => setCleaning(true)}>
          Clean up…
        </button>
      </div>
      {!scan && <p className="muted">Scan first.</p>}
      {scan && (
        <>
          <p data-testid="storage-scan">{describeScan(scan)}</p>
          <ul className="storage-cats">
            {scan.categories.map((c) => (
              <li key={c.key}>
                {c.label}: {formatDecimalBytes(c.bytes)}{' '}
                <span className="muted">{c.selected ? 'Cleaned' : 'Kept'}</span>
              </li>
            ))}
          </ul>
        </>
      )}
      {scan && cleaning && (
        <TypedConfirm word="CLEAN" exact autoFocus action="Clean up" busy={busy} onConfirm={clean} onCancel={() => setCleaning(false)}>
          <p>Removes the files this preset drops from every title. Titles with a running job are skipped.</p>
        </TypedConfirm>
      )}
      {result && <p role="status">{result}</p>}
      <ErrorBanner error={scanError} />
      <ErrorBanner error={error} describe={SERVER} />
    </div>
  )
}
