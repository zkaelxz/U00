import { useId, useState } from 'react'

import { moveSeries } from '../../api/sources'
import { ConfirmButton } from '../../components/ConfirmButton'
import { RetryBanner } from '../../components/RetryBanner'
import { useAction } from '../../hooks/useAction'
import { browserStorage } from '../../hooks/usePersistedState'
import type { MovingSeries, SourceMoveDone, SourceMovePreview } from '../../types/sources'
import { moveLastRead } from '../sources/sourceReadLogic'
import { folderLine, newChapterChoice, refusalReason, reviewLists, staysBehind, type ReviewList, type SeriesKey } from './moveModel'

const CAP = 8

function Names({ items }: { items: { title: string }[] }) {
  if (items.length === 0) return null
  const shown = items.slice(0, CAP).map((c) => c.title || '(no title)')
  return (
    <span className="muted"> {shown.join(', ')}{items.length > CAP ? `, and ${items.length - CAP} more` : ''}</span>
  )
}

export function ReviewLists({ lists }: { lists: ReviewList[] }) {
  return (
    <ul className="move-lists">
      {lists.map((l) => (
        <li key={l.id}>
          {l.text}
          <Names items={l.items} />
        </li>
      ))}
    </ul>
  )
}

type Props = {
  from: MovingSeries
  // The title of the series being moved, and the names of the two sites.
  name: string
  oldSite: string
  site: string
  to: SeriesKey
  preview: SourceMovePreview
  onMoved: (done: SourceMoveDone) => void
  // The comparison went out of date, for example because Baihe restarted.
  onCompareAgain: () => void
}

/** What a move would do to the chapters, then the move itself. Shared by the Move screen and "Move a tracked title here". */
export function MoveReview({ from, name, oldSite, site, to, preview, onMoved, onCompareAgain }: Props) {
  const [seen, setSeen] = useState(preview.mark_new_seen_default)
  const group = useId()
  const move = useAction(async () => {
    const done = await moveSeries(from, to.source, to.series_id, seen)
    if (from.kind === 'tracked') moveLastRead(browserStorage(), from, to, done, { title: name, site })
    onMoved(done)
  })
  const saved = from.kind === 'saved'
  const choice = newChapterChoice(preview.new.length)
  const folder = folderLine(preview, from.kind)
  // The server refuses this one: the new series keeps the folder it has.
  const refused = saved && preview.save_folder === 'separate'

  return (
    <div className="move-review" data-testid="move-preview">
      <div aria-live="polite">
        <ReviewLists lists={reviewLists(preview, from.kind, oldSite, site)} />
        {preview.warnings.map((w) => <p key={w} className="warn">{w}</p>)}
        {refused && <p className="warn">So this folder can't be continued from {site}.</p>}
      </div>
      {!saved && preview.new.length > 0 && (
        <fieldset className="move-choice">
          <legend>{choice.legend}</legend>
          <label>
            <input type="radio" name={group} checked={!seen} disabled={move.busy} onChange={() => setSeen(false)} />
            <span>{choice.announce}</span>
          </label>
          <label>
            <input type="radio" name={group} checked={seen} disabled={move.busy} onChange={() => setSeen(true)} />
            <span>{choice.seen}</span>
          </label>
        </fieldset>
      )}
      {folder && <p>{folder}</p>}
      {!refused && <p className="muted">{staysBehind(from.kind)}</p>}
      <RetryBanner
        error={move.error}
        busy={move.busy}
        onRetry={refusalReason(move.error) === 'SERIES_NOT_LOADED' ? onCompareAgain : move.retry}
        describe={{ serverText: true, conflictAsTitle: true }}
      />
      {!refused && (
        <div className="move-actions">
          <ConfirmButton
            label={saved ? `Continue from ${site}…` : 'Move…'}
            verb={saved ? 'continue' : 'move'}
            confirmLabel={saved ? `Confirm: continue from ${site}` : 'Confirm move'}
            name={name}
            tone="primary"
            busy={move.busy}
            onConfirm={() => void move.run()}
          />
        </div>
      )}
    </div>
  )
}
