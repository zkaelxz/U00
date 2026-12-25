import { useEffect, useRef, useState } from 'react'

import { previewMove, seriesJobId, startSeries } from '../../api/sources'
import { ExternalLink } from '../../components/ExternalLink'
import { buttonClass } from '../../components/uiClasses'
import { useAction } from '../../hooks/useAction'
import type { MigrateCandidate, MovingSeries, SeriesResult, SourceMoveDone, SourceMovePreview } from '../../types/sources'
import { SearchCover } from '../sources/SearchCover'
import { SourceErrorLine } from '../sources/SearchPanel'
import { describeSourceError, sourceProgressPercent } from '../sources/sourcesFormat'
import { isSameJobConflict, seriesSafeHref } from '../sources/sourcesSeries'
import { useSourcesJob } from '../sources/useSourcesJob'
import { refusalReason } from './moveModel'
import { MoveReview } from './MoveReview'

type Props = {
  from: MovingSeries
  name: string
  oldSite: string
  pick: MigrateCandidate
  site: string
  remote: boolean
  onMoved: (done: SourceMoveDone) => void
  onBack: () => void
}

/** The picked match's chapters beside the ones here. A match the search did not read is opened on its site first. */
export function CompareMatch({ from, name, oldSite, pick, site, remote, onMoved, onBack }: Props) {
  const jobId = seriesJobId(pick.source)
  const job = useSourcesJob<SeriesResult>(jobId, { reattachOn409: false })
  const { start } = job
  const [preview, setPreview] = useState<SourceMovePreview | null>(null)
  // `opened`: the series was read for this, so being told to open it is an answer, not a reason to read it once more.
  const { run, error: notCompared } = useAction(async (opened: boolean) => {
    setPreview(null)
    try {
      setPreview(await previewMove(from, pick.source, pick.series_id))
    } catch (e) {
      if (opened || refusalReason(e) !== 'SERIES_NOT_LOADED') throw e
      start(() => startSeries(pick.source, pick.series_id))
    }
  })
  useEffect(() => {
    void run(false)
  }, [run])
  const read = job.startedHere ? job.result : null
  useEffect(() => {
    if (read) void run(true)
  }, [read, run])
  const headRef = useRef<HTMLHeadingElement>(null)
  useEffect(() => headRef.current?.focus(), [])

  const opening = job.startedHere && job.status === 'running'
  const error = notCompared ?? job.startError ?? (job.startedHere ? job.error : null)
  const copy = isSameJobConflict(error, jobId)
    ? { text: `Another series from ${site} is still loading. Try again in a moment.` }
    : describeSourceError(error, site, remote)
  const again = () => {
    job.reset()
    void run(false)
  }
  const href = seriesSafeHref(pick.url)

  return (
    <section className="card move-compare" aria-label="Review the move">
      <button type="button" className={buttonClass('ghost', 'md', 'sources-back')} onClick={onBack}>‹ Other matches</button>
      <div className="move-pick">
        <SearchCover entry={pick} />
        <div>
          <h2 ref={headRef} tabIndex={-1}>{pick.title}</h2>
          <p className="muted">{site}{href && <> · <ExternalLink href={href}>Open on site</ExternalLink></>}</p>
        </div>
      </div>
      {error ? (
        <SourceErrorLine copy={{ ...copy, retry: true }} onRetry={again} />
      ) : !preview && (
        <p role="status">
          {opening ? `${job.message || `Opening it on ${site}…`}${sourceProgressPercent(job.progress)}` : 'Comparing the chapters…'}
          {opening && <>{' '}· <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => void job.cancel()}>Cancel</button></>}
        </p>
      )}
      {preview && (
        <MoveReview from={from} name={name} oldSite={oldSite} site={site} to={pick} preview={preview} onMoved={onMoved} onCompareAgain={again} />
      )}
    </section>
  )
}
