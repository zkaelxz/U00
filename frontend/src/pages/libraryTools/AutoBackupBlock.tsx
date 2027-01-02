/*
 * Library tools > Backup > Automatic backups : a scheduled backup (on unless
 * the owner turns it off) that keeps rotating copies (one a day for the last
 * 7 days, plus the first of each of the last 4 weeks), plus "Back up now", which adds a copy. The copies are listed newest first; restoring a
 * drama from one, or deleting one, is the card below (SnapshotBlock).
 * PC only: the Backup tab is left out away from the PC, and nothing is
 * fetched until /api/meta has answered.
 *
 * Each change sends only the field that changed.
 */
import { useCallback, useEffect, useId, useRef, useState } from 'react'

import { backUpNow, getBackupSettings, getKeepPreview, getSnapshot, updateBackupSettings } from '../../api/backups'
import { getPcMode, loadPcMode } from '../../api/pcOnly'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { Toggle } from '../../components/Toggle'
import { safeDetail } from '../../components/errorMessages'
import { buttonClass } from '../../components/uiClasses'
import { useJob, useJobRun } from '../../hooks/useJob'
import { useLatestWrite } from '../../hooks/useLatestWrite'
import {
  AUTO_BACKUP_JOB_ID, type AutoBackupSettings, type AutoBackupSettingsUpdate, type BackupFrequency,
  type KeepPreview, type SnapshotInfo,
} from '../../types/backups'
import { jobFailed, jobSucceeded } from '../../types/jobs'
import {
  DEFAULT_FOLDER_TEXT, FOLDER_RULES, FREQUENCY_OPTIONS, KEEP_OPTIONS, OFF_TEXT, ROTATION_NOTE, SAME_DRIVE_NOTE, UNMANAGED_LABEL, UNMANAGED_NOTE, changedSettings,
  describeCopy, describeSnapshot, folderChange, folderProblemText, formatWhen, mediaBackupLines, nextRunText, overdueText, serverSentence, splitCopies,
} from '../backupsFormat'
import { adminPercent } from '../libraryAdmin/libraryAdmin'
import '../backups.css'

const SERVER = { pcOnly: true, serverText: true } as const

export function AutoBackupBlock({ onBackupFinished }: { onBackupFinished?: () => void } = {}) {
  const [settings, store] = useLatestWrite<AutoBackupSettings>()
  const [snapshot, setSnapshot] = useState<SnapshotInfo | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [folderDraft, setFolderDraft] = useState('')
  const [folderError, setFolderError] = useState<string | null>(null)
  const [folderNote, setFolderNote] = useState<string | null>(null)
  const savingFolder = useRef(false)
  const [starting, setStarting] = useState(false)
  const [startError, setStartError] = useState<unknown>(null)
  const [finished, setFinished] = useState<string | null>(null)
  const [runId, setRun, runKey] = useJobRun()
  const freqLabel = useId()
  const keepLabel = useId()
  const [keepAsk, setKeepAsk] = useState<{ keep: number; doomed: KeepPreview['would_delete'] } | null>(null)

  const loadSnapshot = useCallback(
    () => getSnapshot().then((s) => { setSnapshot(s); return s }, () => { setSnapshot(null); return null }),
    [],
  )

  const loadSettings = useCallback(
    () =>
      store.read(getBackupSettings).then(
        (s) => {
          setFolderDraft(s.folder)
          return s
        },
        (e: unknown) => {
          setError(e)
          return null
        },
      ),
    [store],
  )

  // Wait for /api/meta first, so a viewer away from the PC makes no calls here.
  useEffect(() => {
    let live = true
    void loadPcMode().then(() => {
      if (!live || getPcMode() === 'remote') return
      void loadSettings().then((s) => {
        // A scheduled run already going: follow it.
        if (live && s?.running) setRun(AUTO_BACKUP_JOB_ID)
      })
      void loadSnapshot()
    })
    return () => {
      live = false
    }
  }, [loadSettings, loadSnapshot, setRun])

  const { job, error: pollError, done } = useJob(runId, {
    runKey,
    onDone: (j) => {
      setFinished(jobSucceeded(j) ? 'Backup finished.' : null)
      void loadSettings()
      void loadSnapshot()
      if (jobSucceeded(j)) onBackupFinished?.()
    },
  })
  const running = starting || (!!runId && !done && !pollError)

  const save = (next: AutoBackupSettingsUpdate) => {
    if (!settings) return
    const changes = changedSettings(settings, next)
    if (!Object.keys(changes).length) return
    setError(null)
    store.write(changes, () => updateBackupSettings(changes)).catch(setError)
  }

  // A lower limit deletes old copies at the next backup, so the list is shown and confirmed first.
  const chooseKeep = (keep: number) => {
    if (!settings || keep === settings.keep_copies) return
    setError(null)
    getKeepPreview(keep).then(
      (p) => {
        if (p.would_delete.length) setKeepAsk({ keep, doomed: p.would_delete })
        else {
          setKeepAsk(null)
          save({ keep_copies: keep })
        }
      },
      setError,
    )
  }

  const confirmKeep = () => {
    if (!keepAsk) return
    const { keep } = keepAsk
    setKeepAsk(null)
    store.write({}, () => updateBackupSettings({ keep_copies: keep, confirm_delete: true })).catch(setError)
  }

  const saveFolder = () => {
    if (!settings || savingFolder.current) return
    const next = folderChange(folderDraft, settings.folder)
    if (next === null) return
    savingFolder.current = true
    setFolderError(null)
    setFolderNote(null)
    // The folder shows only once the server has accepted it.
    store.write({}, () => updateBackupSettings({ folder: next })).then(
      (s) => {
        savingFolder.current = false
        setFolderDraft(s.folder)
        setFolderNote('Folder saved.')
      },
      (e: unknown) => {
        savingFolder.current = false
        setFolderError(serverSentence(e, FOLDER_RULES))
      },
    )
  }

  // A new copy never replaces one, so there is nothing to confirm.
  const start = () => {
    setStarting(true)
    setStartError(null)
    setFinished(null)
    backUpNow().then(
      () => {
        setStarting(false)
        setRun(AUTO_BACKUP_JOB_ID)
      },
      (e: unknown) => {
        setStarting(false)
        setStartError(e)
      },
    )
  }

  const folderDirty = !!settings && folderChange(folderDraft, settings.folder) !== null
  const lastRun = settings && formatWhen(settings.last_run_at)
  const lastAttempt = settings && formatWhen(settings.last_attempt_at)
  const next = settings && nextRunText(settings)
  const overdue = settings && overdueText(settings)
  const j = job
  const { managed, unmanaged } = splitCopies(snapshot?.copies ?? [])

  return (
    <div className="auto-backup">
      <p className="settings-note">
        {settings?.keep_copies
          ? `Keeps the newest ${settings.keep_copies} copies this library made, plus any kept for their files and the one made before the last update. Older ones are deleted after each backup.`
          : ROTATION_NOTE}
      </p>
      {settings?.same_drive_as_library && (
        <p className="settings-note" role="status" data-testid="auto-backup-same-drive">
          {SAME_DRIVE_NOTE}
        </p>
      )}
      <ErrorBanner error={error} onDismiss={() => setError(null)} describe={SERVER} />
      {!settings ? (
        !error && <p className="muted">Loading…</p>
      ) : (
        <>
          <div className="setting-list">
            <Field label="Back up automatically" help="Runs while Baihe is running; it checks once an hour whether a backup is due.">
              <Toggle checked={settings.enabled} onChange={(v) => save({ enabled: v })} />
            </Field>
            <div className="field-item backup-frequency">
              <div className="field-label-row">
                <span id={freqLabel}>How often</span>
              </div>
              <div className="field-control">
                <div className="segmented" role="radiogroup" aria-labelledby={freqLabel}>
                  {FREQUENCY_OPTIONS.map(([value, label]) => (
                    <label key={value}>
                      <input
                        type="radio"
                        name={`${freqLabel}-frequency`}
                        value={value}
                        checked={settings.frequency === value}
                        onChange={() => save({ frequency: value as BackupFrequency })}
                      />
                      <span>{label}</span>
                    </label>
                  ))}
                </div>
              </div>
            </div>
            <div className="field-item backup-keep">
              <div className="field-label-row">
                <span id={keepLabel}>Copies to keep</span>
              </div>
              <div className="field-control">
                <div className="segmented" role="radiogroup" aria-labelledby={keepLabel}>
                  {KEEP_OPTIONS.map(([value, label]) => (
                    <label key={value}>
                      <input
                        type="radio"
                        name={`${keepLabel}-keep`}
                        value={value}
                        checked={settings.keep_copies === value}
                        onChange={() => chooseKeep(value)}
                      />
                      <span>{label}</span>
                    </label>
                  ))}
                </div>
              </div>
            </div>
            {keepAsk && (
              <div className="settings-note" role="alert" data-testid="auto-backup-keep-confirm">
                <p>
                  Keeping {keepAsk.keep || 'the standard number of'} copies deletes {keepAsk.doomed.length} older{' '}
                  {keepAsk.doomed.length === 1 ? 'copy' : 'copies'} after the next backup. This cannot be undone:
                </p>
                <ul className="backup-copies">
                  {keepAsk.doomed.map((c) => (
                    <li key={c.name}>{formatWhen(c.created_at) ?? c.name}</li>
                  ))}
                </ul>
                <p className="muted">Copies you made by hand, other libraries' copies and the one made before the last update stay.</p>
                <div className="settings-actions">
                  <button type="button" className={buttonClass('primary')} onClick={confirmKeep}>
                    Delete them and keep {keepAsk.keep}
                  </button>
                  <button type="button" className={buttonClass('secondary')} onClick={() => setKeepAsk(null)}>
                    Cancel
                  </button>
                </div>
              </div>
            )}
            <Field
              label="Include media (audio, video, pages)"
              help="Off: text (with each novel's own text), translations and settings only (small, fast). On: also all audio, video and page images (can be large)."
            >
              <Toggle checked={settings.include_media} onChange={(v) => save({ include_media: v })} />
            </Field>
          </div>

          <form
            className="settings-form"
            onSubmit={(e) => {
              e.preventDefault()
              saveFolder()
            }}
          >
            <Field
              label="Backup folder"
              help="Empty keeps automatic copies in backups\auto inside your library. Manual backups and exports are in backups\. Otherwise a full path to an existing folder outside the library."
              error={folderError ?? folderProblemText(settings, folderDraft)}
            >
              <input
                value={folderDraft}
                placeholder={DEFAULT_FOLDER_TEXT}
                spellCheck={false}
                autoComplete="off"
                onChange={(e) => {
                  setFolderDraft(e.target.value)
                  setFolderError(null)
                  setFolderNote(null)
                }}
                onBlur={saveFolder}
              />
            </Field>
            {folderDirty && (
              <div className="settings-actions">
                <button type="submit" className={buttonClass('secondary')}>
                  Save folder
                </button>
              </div>
            )}
          </form>
          {folderNote && (
            <p className="muted" role="status">
              {folderNote}
            </p>
          )}

          <div className="backup-status" data-testid="auto-backup-status">
            {!settings.enabled && (
              <p className="error" role="status" data-testid="auto-backup-off">
                {OFF_TEXT}
              </p>
            )}
            {overdue && <p className="error" role="status" data-testid="auto-backup-overdue">{overdue}</p>}
            <p>
              {lastRun ? `Last backup: ${lastRun}.` : 'No backup has run yet.'}
              {lastRun && settings.last_note ? ` ${settings.last_note}` : ''}
            </p>
            {mediaBackupLines(settings).map((line) => <p key={line}>{line}</p>)}
            {next && <p>{next}</p>}
            {settings.last_error && (
              <p className="error">
                {lastAttempt ? `Last attempt (${lastAttempt}) failed: ` : 'Last attempt failed: '}
                {safeDetail(settings.last_error) ?? 'see the app log.'}
              </p>
            )}
            <p className="muted" data-testid="auto-backup-snapshot">
              Newest copy: {describeSnapshot(snapshot)}
            </p>
            {managed.length > 0 && (
              <ul className="backup-copies scroll-box" tabIndex={0} aria-label="Backup copies, newest first" data-testid="auto-backup-copies">
                {managed.map((c) => (
                  <li key={c.name}>{describeCopy(c)}</li>
                ))}
              </ul>
            )}
            {unmanaged.length > 0 && (
              <>
                <p className="muted">
                  {UNMANAGED_LABEL}: {UNMANAGED_NOTE}
                </p>
                <ul className="backup-copies scroll-box" tabIndex={0} aria-label={UNMANAGED_LABEL} data-testid="auto-backup-unmanaged">
                  {unmanaged.map((c) => (
                    <li key={c.name}>{describeCopy(c)}</li>
                  ))}
                </ul>
              </>
            )}
          </div>

          <div className="settings-actions">
            <button
              type="button"
              className={buttonClass('primary')}
              disabled={running || settings.running}
              onClick={start}
            >
              {starting ? 'Starting…' : 'Back up now'}
            </button>
          </div>
          <div aria-live="polite">
            {running && (
              <p className="muted" data-testid="auto-backup-job">
                {j?.status === 'queued' ? 'Waiting for another job…' : 'Backing up…'}
                {j && adminPercent(j.progress) && ` ${adminPercent(j.progress)}`}
              </p>
            )}
            {!running && finished && <p role="status">{finished}</p>}
            {j && done && jobFailed(j) && !settings.last_error && (
              <p className="error" role="alert">
                {(j.error && safeDetail(j.error)) || 'The backup failed. Details are in the app log.'}
              </p>
            )}
          </div>
          <ErrorBanner error={startError} onDismiss={() => setStartError(null)} describe={SERVER} />
          <ErrorBanner error={pollError} />
        </>
      )}
    </div>
  )
}
