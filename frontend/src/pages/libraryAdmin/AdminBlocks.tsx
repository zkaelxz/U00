import { useEffect, useState } from 'react'

import { listAdminUsers } from '../../api/adminUsers'
import {
  cleanStorage, restoreBackup, scanStorage, startBackup, startExport, startUserBackup,
} from '../../api/libraryAdmin'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { Toggle } from '../../components/Toggle'
import { TypedConfirm } from '../../components/TypedConfirm'
import { useJobs } from '../../hooks/useJobs'
import type { AdminUser } from '../../types/adminUsers'
import {
  ADMIN_JOB_IDS, STORAGE_PRESETS, type LibraryStorageScan, type StoragePreset,
} from '../../types/libraryAdmin'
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
        help="Only these titles and series, with their media. No other person's items and no sign-in data. Restore it into a new install."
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

export function RestoreBlock() {
  const [file, setFile] = useState<File | null>(null)
  const [inputKey, setInputKey] = useState(0)
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(false)
  const [mediaKept, setMediaKept] = useState(false)
  const [previousKept, setPreviousKept] = useState(false)
  const [accountsRestored, setAccountsRestored] = useState(0)
  const [titlesReassigned, setTitlesReassigned] = useState(0)
  const [leftBehind, setLeftBehind] = useState<string[]>([])
  const [error, setError] = useState<unknown>(null)

  // Reads the shared jobs list, refreshed when a file is picked, so the list is not stale when Restore is offered.
  const { jobs, reload: reloadJobs } = useJobs()
  useEffect(() => {
    if (file) reloadJobs()
  }, [file, reloadJobs])
  const jobsBusy = !!file && !done && anyJobActive(jobs ?? [])

  const restore = () => {
    if (!file) return
    setBusy(true)
    setError(null)
    restoreBackup(file).then(
      (r) => {
        setBusy(false)
        setMediaKept(Boolean(r.media_kept))
        setPreviousKept(Boolean(r.previous_library_kept))
        setAccountsRestored(r.accounts_restored ?? 0)
        setTitlesReassigned(r.titles_reassigned ?? 0)
        setLeftBehind(r.folders_left_behind ?? [])
        setDone(true)
        setFile(null)
      },
      (e: unknown) => {
        setBusy(false)
        setError(e)
      },
    )
  }

  const cancel = () => {
    setFile(null)
    setError(null)
    setInputKey((k) => k + 1)
  }

  return (
    <div className="admin-block">
      {done ? (
        <div className="actions" role="status">
          <span>
            Restored.
            {mediaKept && ' Your media files were kept: this backup holds only the database.'}
            {previousKept &&
              ' Some files could not be moved into the restored library, so the previous library' +
                ' was kept in the folder ending in .pre_restore_ beside it. Check the library' +
                ' before deleting that folder (Storage > Previous library).'}
            {leftBehind.length > 0 &&
              ` Folders this backup does not have stayed in the previous library: ${leftBehind.join(', ')}.`}
            {accountsRestored > 0 &&
              ` This library had no accounts, so the ${accountsRestored} account${accountsRestored === 1 ? '' : 's'} in` +
                ` the backup ${accountsRestored === 1 ? 'was' : 'were'} restored as members. Make yourself an admin again with python -m api grant-admin <email> at the PC, and give extra rights back on the People page. A followed live channel set to "Captions start automatically" for one of these accounts turns to "Notify me" at its next check; set it back on the Live page once you are an admin again.`}
            {titlesReassigned > 0 &&
              ` This library kept its own accounts, so ${titlesReassigned} title${titlesReassigned === 1 ? '' : 's'}` +
                ` went to the account with the same email, or to the PC owner where there was none.`}
          </span>
          <button type="button" className={buttonClass('primary')} onClick={() => window.location.reload()}>
            Reload
          </button>
        </div>
      ) : (
        <>
          <Field label="Backup file" help="A .zip made by Back up library.">
            <input
              key={inputKey}
              type="file"
              accept=".zip"
              onChange={(e) => {
                setFile(e.target.files?.[0] ?? null)
                setError(null)
              }}
            />
          </Field>
          {file && (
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
              <p>
                Replaces the whole library with this backup. Back up first if unsure. Everyone will
                need to sign in again.
              </p>
              <p className="muted">
                A database-only backup keeps your current media for the titles it holds and brings back the
                novel text it has; a different current text is kept in the title's kept_media folder. Media of titles
                added since that backup, and folders the backup does not have, stay in the previous library
                beside this one (Storage &gt; Previous library) until you delete it. Accounts come from the
                backup only when this library has none; otherwise the current accounts stay.
              </p>
            </TypedConfirm>
          )}
          {busy && <p className="muted" role="status">Uploading and restoring… keep this tab open.</p>}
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
