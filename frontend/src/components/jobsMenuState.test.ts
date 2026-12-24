import { describe, expect, it } from 'vitest'

import type { JobRecord } from '../types/jobs'
import { testJob } from '../types/jobFixture'
import { activeCount, attentionLinkText, badgeText, jobsButtonLabel, menuJobs } from './jobsMenuState'

const job = (id: string, status: string): JobRecord => testJob({
  job_id: id, status, progress: null, message: '', error: null, description: id,
  gpu_touching: false, started_at: 1, finished_at: null, updated_at: 1,
})

describe('jobsMenuState', () => {
  it('counts queued and running only', () => {
    expect(activeCount([job('a', 'running'), job('b', 'queued'), job('c', 'done')])).toBe(2)
    expect(activeCount([])).toBe(0)
  })
  it('lists what is running or waiting, and nothing that ended', () => {
    const jobs = [job('d', 'done'), job('r', 'running'), job('e', 'error'), job('q', 'queued'), job('c', 'cancelled')]
    expect(menuJobs(jobs).map((j) => j.job_id)).toEqual(['r', 'q'])
  })
  it('never cuts active jobs', () => {
    const jobs = Array.from({ length: 8 }, (_, i) => job(`r${i}`, 'running'))
    expect(menuJobs(jobs)).toHaveLength(8)
  })
  it('labels the button', () => {
    expect(jobsButtonLabel(0)).toBe('Jobs')
    expect(jobsButtonLabel(1)).toBe('Jobs, 1 active')
    expect(jobsButtonLabel(3)).toBe('Jobs, 3 active')
    expect(badgeText(120)).toBe('99+')
  })
  it('names the jobs that need a look', () => {
    expect(attentionLinkText(1)).toBe('1 job needs attention')
    expect(attentionLinkText(4)).toBe('4 jobs need attention')
  })
})
