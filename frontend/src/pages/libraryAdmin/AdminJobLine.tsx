import { artifactDownloadUrl } from '../../api/libraryAdmin'
import { SettingsMentions } from '../../components/SettingLink'
import { ErrorBanner } from '../../components/ErrorBanner'
import { safeDetail } from '../../components/errorMessages'
import { jobFailed, jobSucceeded } from '../../types/jobs'
import type { ArtifactKind } from '../../types/libraryAdmin'
import { formatDecimalBytes, adminPercent } from './libraryAdmin'
import type { AdminJob } from './useAdminJob'
import { buttonClass } from '../../components/uiClasses'

/** "Working… 40% · Cancel" while running; the failure or download link after. */
export function AdminJobLine({ job, busyText, artifact, showLink = true }: {
  job: AdminJob
  busyText: string
  artifact?: ArtifactKind
  showLink?: boolean
}) {
  const j = job.job
  return (
    <div className="admin-job" aria-live="polite">
      {job.active && (
        <p className="actions">
          <span data-testid="admin-job-status">
            {j?.status === 'queued' ? 'Waiting for another job…' : busyText}
            {j && adminPercent(j.progress) && ` ${adminPercent(j.progress)}`}
          </span>
          {j && (
            <button type="button" className={buttonClass('ghost', 'sm')} onClick={job.cancel}>
              Cancel
            </button>
          )}
        </p>
      )}
      {j && job.done && jobFailed(j) && (
        <p className="error" role="alert">
          {j.status === 'cancelled'
            ? 'Cancelled.'
            : <SettingsMentions text={(j.error && safeDetail(j.error)) || 'The job failed. Details are in the app log.'} />}
        </p>
      )}
      {/* It says what the file lacks: skipped files, a damaged sources.db. */}
      {artifact && j && job.done && jobSucceeded(j) && j.message && <p className="muted">{safeDetail(j.message)}</p>}
      <ErrorBanner error={job.pollError} />
      {artifact && showLink && job.info && !job.active && (
        <p>
          <a href={artifactDownloadUrl(artifact)} download={job.info.name} data-testid={`download-${artifact}`}>
            Download {job.info.name}
          </a>{' '}
          <span className="muted">({formatDecimalBytes(job.info.size)})</span>
        </p>
      )}
    </div>
  )
}
