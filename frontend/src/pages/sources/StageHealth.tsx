/*
 * What works on one site, part by part (search, series page, chapter list, chapter pages), as the site's
 * normal use last went. "Check now" is for whoever doesn't want to wait for that: a job that asks the site
 * for one thing per part.
 */
import { useEffect, useId, useRef } from 'react'

import { checkSourceStages, stageCheckJobId } from '../../api/sources'
import { Badge } from '../../components/Badge'
import { ErrorBanner } from '../../components/ErrorBanner'
import { buttonClass } from '../../components/uiClasses'
import type { SourceDetail, SourceHealth, StageCheckResult } from '../../types/sources'
import { canCheckStages, stageLabel, stageLine, stageState } from './sourcesFormat'
import { useSourcesJob } from './useSourcesJob'

type Props = {
  detail: SourceDetail
  // Away from the PC the record is only shown.
  readOnly: boolean
  // A check started here has finished: how the site is doing now.
  onHealth: (h: SourceHealth) => void
}

export function StageHealth({ detail, readOnly, onHealth }: Props) {
  const stages = detail.health_detail.stages ?? []
  const job = useSourcesJob<StageCheckResult>(readOnly || !stages.length ? null : stageCheckJobId(detail.name))
  const checking = job.status === 'running'
  const done = job.status === 'done' && job.startedHere ? job.result : null
  const helpId = useId()

  const told = useRef<StageCheckResult | null>(null)
  useEffect(() => {
    if (!done || told.current === done) return
    told.current = done
    onHealth(done.health)
  }, [done, onHealth])

  if (!stages.length) return null
  return (
    <div className="source-stages" role="group" aria-label={`What works: ${detail.display_name}`}>
      <h2 className="subhead">What works</h2>
      <ul>
        {stages.map((s) => {
          const state = stageState(s.light)
          const times = stageLine(s)
          return (
            <li key={s.stage}>
              <strong>{stageLabel(s)}</strong>
              <Badge tone={state.tone}>{state.text}</Badge>
              {times && <span className="muted">{times}</span>}
              {done?.notes[s.stage] && <span className="muted source-stage-note">{done.notes[s.stage]}</span>}
            </li>
          )
        })}
      </ul>
      {!readOnly && canCheckStages(detail) && (
        <div className="actions">
          <button
            type="button"
            className={buttonClass('secondary', 'sm')}
            aria-describedby={helpId}
            disabled={checking}
            onClick={() => job.start(() => checkSourceStages(detail.name))}
          >
            {checking ? 'Checking…' : 'Check now'}
          </button>
          <span className="muted" id={helpId}>
            Asks the site for one thing per part, at its usual pace. It opens no browser and loads no pictures.
          </span>
        </div>
      )}
      <ErrorBanner
        error={job.startError ?? (job.startedHere ? job.error : null)}
        onDismiss={job.startError ? job.clearStartError : job.reset}
        describe={{ pcOnly: true, serverText: true }}
      />
    </div>
  )
}
