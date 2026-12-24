import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { JobRecord } from '../../types/jobs'
import { AdminJobLine } from './AdminJobLine'
import type { AdminJob } from './useAdminJob'

const finished = (over: Partial<JobRecord>): AdminJob =>
  ({ job: { status: 'done', outcome: 'ok', result: null, ...over }, active: false, done: true, info: null, pollError: null } as unknown as AdminJob)

describe('AdminJobLine', () => {
  it('shows what a finished backup lacks', () => {
    const note = '1 file could not be read and is not in this backup: audio.wav (Locked).'
    const html = renderToStaticMarkup(<AdminJobLine job={finished({ result: { name: 'b.zip', note } })} busyText="Backing up…" artifact="backup" />)
    expect(html).toContain(note)
  })

  it('shows no note for a job that has none or failed', () => {
    const quiet = '<div class="admin-job" aria-live="polite"></div>'
    expect(renderToStaticMarkup(<AdminJobLine job={finished({ result: { name: 'b.zip' } })} busyText="Backing up…" />)).toBe(quiet)
    expect(renderToStaticMarkup(<AdminJobLine job={finished({ status: 'error', error: 'No space.', result: { note: 'x-note' } })} busyText="Backing up…" />))
      .not.toContain('x-note')
  })
})
