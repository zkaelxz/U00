import { useState } from 'react'

import { previewMove } from '../../api/sources'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { buttonClass } from '../../components/uiClasses'
import { useAction } from '../../hooks/useAction'
import type { MovingSeries, OpenSeries, SourceMovePreview, TrackedSeries } from '../../types/sources'
import { MoveReview } from '../moveSeries/MoveReview'
import { Moved } from '../moveSeries/UndoMove'
import '../moveSeries/moveSeries.css'

type Props = {
  // The open series and its site's name.
  to: OpenSeries
  site: string
  // Tracked series that can move here, each with its site's name.
  candidates: { tracked: TrackedSeries; site: string }[]
  onTracked: (list: TrackedSeries[]) => void
}

const keyOf = (t: TrackedSeries) => `${t.source}:${t.series_id}`
const nameOf = (t: TrackedSeries) => t.title || t.series_id

/** "Move a tracked title here": compare a tracked series' chapters with the open series, then re-point the link. */
export function MoveHere({ to, site, candidates, onTracked }: Props) {
  const [pick, setPick] = useState('')
  const [preview, setPreview] = useState<SourceMovePreview | null>(null)
  const [moved, setMoved] = useState<{ id: number; name: string } | null>(null)
  const chosen = candidates.find((c) => keyOf(c.tracked) === pick)
  const from: MovingSeries | null = chosen ? { kind: 'tracked', source: chosen.tracked.source, series_id: chosen.tracked.series_id } : null
  const compare = useAction(async () => {
    setPreview(null)
    if (from) setPreview(await previewMove(from, to.source, to.series_id))
  })

  if (moved) {
    return <Moved kind="tracked" site={site} id={moved.id} to={to} name={moved.name} just link={false} onUndone={(list) => { setMoved(null); onTracked(list) }} />
  }
  if (candidates.length === 0) return null
  return (
    <div className="sources-move" role="group" aria-label="Move a tracked title here">
      <h3>Move a tracked title here</h3>
      <p className="muted">
        Point a title you already track at this series. Saved chapters and translated pages stay as they are.
      </p>
      <Field label="Tracked title">
        <select
          value={pick}
          disabled={compare.busy}
          onChange={(e) => {
            setPick(e.target.value)
            setPreview(null)
          }}
        >
          <option value="">Pick a tracked title…</option>
          {candidates.map((c) => (
            <option key={keyOf(c.tracked)} value={keyOf(c.tracked)}>
              {nameOf(c.tracked)} · {c.site}
            </option>
          ))}
        </select>
      </Field>
      <div className="actions">
        <button type="button" className={buttonClass('secondary')} disabled={!from || compare.busy} onClick={() => void compare.run()}>
          {compare.busy ? 'Comparing…' : 'Compare chapters'}
        </button>
      </div>
      <ErrorBanner error={compare.error} onDismiss={compare.clearError} describe={{ serverText: true }} />
      {preview && from && chosen && (
        <MoveReview
          from={from} name={nameOf(chosen.tracked)} oldSite={chosen.site} site={site} to={to} preview={preview} onCompareAgain={() => void compare.run()}
          onMoved={(done) => {
            setPreview(null)
            setMoved({ id: done.migration_id, name: nameOf(chosen.tracked) })
            onTracked(done.tracked)
          }}
        />
      )}
    </div>
  )
}
