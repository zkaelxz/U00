import { useId } from 'react'

import { buttonClass } from '../../../../components/uiClasses'
import { KeyHint } from '../../../../components/KeyHint'
import { usePersistedState } from '../../../../hooks/usePersistedState'
import type { StepKind } from '../../../../types/review'
import { gapChipLabel, gapStepText } from './gapModel'
import { JUMP_KEYS, JUMP_KINDS, JUMP_ONE, jumpKindLabel, pickJumpKind, type JumpKind } from './reviewLogic'
import { JumpInput } from './ReviewToolbar'

interface Props {
  flaggedCount: number
  unreviewedCount: number
  noSpeakerCount?: number
  onMove: (delta: 1 | -1, kind?: StepKind) => void
  gapCount?: number
  onGap?: () => void
}

// Simple view's step buttons: previous/next flagged, "Next line to check" and "Next with no speaker"; a button shows only while it has somewhere to go.
export function LineStepButtons({ flaggedCount, unreviewedCount, noSpeakerCount = 0, onMove, gapCount = 0, onGap }: Props) {
  if (!flaggedCount && !unreviewedCount && !noSpeakerCount && !gapCount) return null
  return (
    <div className="review-flagnav" role="group" aria-label="Move between lines">
      {!!flaggedCount && (
        <>
          <button type="button" className={buttonClass('secondary', 'sm')} title="Key: Alt+↑" aria-keyshortcuts="Alt+ArrowUp" onClick={() => onMove(-1)}>
            ‹ Previous flagged<KeyHint keys="Alt+↑" />
          </button>
          <button type="button" className={buttonClass('secondary', 'sm')} title="Key: Alt+↓" aria-keyshortcuts="Alt+ArrowDown" onClick={() => onMove(1)}>
            Next flagged ›<KeyHint keys="Alt+↓" />
          </button>
        </>
      )}
      {!!unreviewedCount && (
        <button type="button" className={buttonClass('secondary', 'sm')} title="Not marked checked yet" onClick={() => onMove(1, 'unreviewed')}>
          Next line to check ›
        </button>
      )}
      {!!noSpeakerCount && (
        <button type="button" className={buttonClass('secondary', 'sm')} title="Key: N (Shift+N goes back)" aria-keyshortcuts="N" onClick={() => onMove(1, 'no_speaker')}>
          Next with no speaker ({noSpeakerCount}) ›<KeyHint keys="N" />
        </button>
      )}
      {!!gapCount && onGap && (
        <button type="button" className={buttonClass('secondary', 'sm')} title="Key: G (Shift+G goes back)" aria-keyshortcuts="G" onClick={onGap}>
          Next gap ({gapCount}) ›<KeyHint keys="G" />
        </button>
      )}
    </div>
  )
}

interface JumpToProps {
  counts: Record<JumpKind, number>
  // No player: gaps can't be found, so Gap says so.
  onMove: (delta: 1 | -1, kind: StepKind) => void
  onGap: (delta: 1 | -1) => void
  // Which gap the last jump went to (1-based, null before the first) and the typed jump to a gap number.
  gapIndex: number | null
  onGoGap: (n: number) => void
  // A phone's More sheet: the kinds as a list of rows, and done is called after a step so the sheet gets out of the way.
  stacked?: boolean
  onDone?: () => void
}

// Jump to: pick what to step through (flagged, not checked, no speaker, gap) and step with ‹ ›; the choice is remembered.
// One control instead of a row of buttons per kind, so the lines start higher.
export function JumpTo({ counts, onMove, onGap, gapIndex, onGoGap, stacked = false, onDone }: JumpToProps) {
  const [remembered, setKind] = usePersistedState<string>('review.jumpKind', 'flagged')
  const kind = pickJumpKind(remembered, counts)
  const name = useId()
  const any = counts[kind] > 0
  const step = (delta: 1 | -1) => {
    if (kind === 'gap') onGap(delta)
    else onMove(delta, kind)
    onDone?.()
  }
  const [prevKey, nextKey] = JUMP_KEYS[kind]
  const arrow = (delta: 1 | -1) => {
    const what = `${delta < 0 ? 'Previous' : 'Next'} ${JUMP_ONE[kind]}`
    return (
      <button type="button" className={stacked ? buttonClass('secondary', 'md') : 'review-jumpto-arrow'} aria-label={what}
              title={`${what} (${delta < 0 ? prevKey : nextKey})`} disabled={!any} onClick={() => step(delta)}>
        {stacked ? (delta < 0 ? '‹ Previous' : 'Next ›') : delta < 0 ? '‹' : '›'}
      </button>
    )
  }
  // A kind with nothing in it is left out: "No speaker 0" and "Gap 0" were noise beside the ones that have somewhere to go.
  const listed = JUMP_KINDS.filter((k) => counts[k] > 0)
  const kinds = listed.length === 0 ? <span className="muted">Nothing to jump to</span> : (
    <span className={stacked ? 'review-sheet-list' : 'review-jumpto-kinds'} role="radiogroup" aria-label="What to jump to">
      {listed.map((k) => {
        const { text, label } = jumpKindLabel(k, counts[k])
        return (
          <label key={k} className={stacked ? 'review-sheet-radio' : 'review-seg'}>
            <input type="radio" name={name} value={k} checked={kind === k} aria-label={label} onChange={() => setKind(k)} />
            <span aria-hidden="true">{text}</span>
          </label>
        )
      })}
    </span>
  )
  const gapPlace = kind === 'gap' && any && (stacked ? (
    <span className="muted">{gapStepText(gapIndex, counts.gap)}</span>
  ) : (
    <span className="review-gap-place" role="group" aria-label={gapChipLabel(gapIndex, counts.gap)}>
      <JumpInput className="review-gap-input" label="Go to gap number" placeholder="#" value={gapIndex === null ? '' : String(gapIndex)} max={counts.gap} onJump={onGoGap} />
      <span aria-hidden="true">/{counts.gap}</span>
    </span>
  ))
  if (stacked) {
    return (
      <div className="review-jumpto is-stacked">
        {kinds}
        <div className="review-jumpto-steps">{arrow(-1)}{gapPlace}{arrow(1)}</div>
      </div>
    )
  }
  return (
    <div className="review-jumpto" role="group" aria-label="Jump to">
      <span className="review-jumpto-title" aria-hidden="true">Jump to</span>
      {arrow(-1)}
      {kinds}
      {gapPlace}
      {arrow(1)}
    </div>
  )
}
