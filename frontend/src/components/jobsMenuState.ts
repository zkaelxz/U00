// Pure helpers for the header Jobs button (JobsMenu.tsx).
import { formatJobDuration, jobTimeLeftText, isActive } from '../pages/diagnosticsFormat'
import type { JobRecord } from '../types/jobs'

export const JOBS_POLL_MS = 10_000
export const HIDE_ON = [401, 403, 404]

/** The panel's rows: everything running or waiting, however many, in the server's order. */
export const menuJobs = (jobs: JobRecord[]) => jobs.filter((j) => isActive(j.status))

export const activeCount = (jobs: JobRecord[]) => menuJobs(jobs).length

export const jobsButtonLabel = (count: number) => (count > 0 ? `Jobs, ${count} active` : 'Jobs')

export const attentionLinkText = (count: number) => (count === 1 ? '1 job needs attention' : `${count} jobs need attention`)

// Counts above 99 read "99+" so the badge stays small.
export const badgeText = (count: number) => (count > 99 ? '99+' : String(count))

export const elapsedText = (job: JobRecord, nowSec: number) => formatJobDuration(job, nowSec)

export const timeLeftText = (job: JobRecord, nowSec: number) => jobTimeLeftText(job, nowSec)
