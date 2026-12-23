import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { testJob } from '../../../../types/jobFixture'
import type { JobRecord } from '../../../../types/jobs'
import { RetranslateSelected } from './RetranslateSelected'

const shown = vi.hoisted(() => ({ job: null as null | JobRecord }))
vi.mock('../../../../hooks/useJob', () => ({
  useJob: () => ({ job: shown.job, error: null }),
  useJobRun: () => [null, () => undefined, 0],
}))
vi.mock('../../../../hooks/useSession', () => ({ useCancelsAnyJob: () => false }))
vi.mock('./useLineSelectionContext', () => ({ useLineSelectionContext: () => ({ selectedIds: [], selectMany() {}, clear() {} }) }))
vi.mock('./lineAiPick', () => ({ useLineAiPick: () => ({ pick: { engine: '', model: '' } }) }))
vi.mock('./LineAiPicker', () => ({ LineAiPicker: () => null }))
vi.mock('../../../../components/Section', () => ({ Section: (p: { children: unknown }) => p.children }))

const done = (over: Partial<JobRecord>) => {
  shown.job = testJob({ status: 'done', ...over })
  return renderToStaticMarkup(<RetranslateSelected dramaId={1} jobRunning={false} onChanged={() => {}} />)
}

describe('a finished re-translate of selected lines', () => {
  it('says the lines are updated only when the run succeeded', () => {
    expect(done({ outcome: 'ok' })).toContain('Done. The lines are updated.')
    const failed = done({ outcome: 'failed', outcome_message: 'Nothing was translated.' })
    expect(failed).not.toContain('lines are updated')
    expect(failed).toContain('Failed: Nothing was translated.')
    const partial = done({ outcome: 'partial', outcome_message: '1 problem(s).' })
    expect(partial).not.toContain('lines are updated')
    expect(partial).toContain('1 problem(s).')
  })
})
