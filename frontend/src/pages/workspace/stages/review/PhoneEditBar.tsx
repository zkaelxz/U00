import type { ReactNode } from 'react'

import { usePublishedHeight } from '../../../../hooks/usePublishedHeight'

import { buttonClass } from '../../../../components/uiClasses'
import { KeyHint } from '../../../../components/KeyHint'
import { lineNumber } from '../../../../lineNumber'
import { DISCARD_WARNING } from './LineRow'
import { PHONE_STEP } from './reviewLogic'
import type { ReviewLine, StepKind } from '../../../../types/review'

interface Props {
  active: ReviewLine
  editing: boolean
  discardWarning?: boolean
  hasMedia: boolean
  // The lines' status message, over the buttons: the list's own place for it is scrolled away while the bar is in use.
  status?: ReactNode
  onCancel: () => void
  onSave: () => void
  onSaveAndNext: () => void
  onPlay: () => void
  onMove: (delta: 1 | -1) => void
  // Null while no line is flagged, unchecked or without a speaker.
  nextKind: StepKind | null
  onNext: (kind: StepKind) => void
  onEdit: () => void
  // Simple's check queue: Skip for now and Looks right, next take the place of the rest; the card's
  // English box opens the editor on a tap, as Edit did, and Play line is on the card.
  queue?: { onSkip: () => void; onLooksRight: () => void }
}

// The phone action bar for the active line.
export function PhoneEditBar({ active, editing, discardWarning, hasMedia, status, onCancel, onSave, onSaveAndNext, onPlay, onMove, nextKind, onNext, onEdit, queue }: Props) {
  const barRef = usePublishedHeight('--editbar-h')
  const step = 'review-editbar-step'
  return (
    <div ref={barRef} className={queue ? 'review-editbar is-queue' : 'review-editbar'} role="toolbar" aria-label="Line actions" onMouseDown={editing ? (e) => e.preventDefault() : undefined}>
      {status}
      <div className="review-editbar-row">
        {editing ? (
          <>
            {discardWarning && <span role="status">{DISCARD_WARNING}</span>}
            <button type="button" className={buttonClass('ghost')} onClick={onCancel}>Cancel</button>
            <button type="button" className={buttonClass('secondary')} onClick={onSave}>Save</button>
            <button type="button" className={buttonClass('primary')} onClick={onSaveAndNext}>Save &amp; next</button>
          </>
        ) : queue ? (
          <>
            <button type="button" aria-label="Skip for now" title="Skip for now" onClick={queue.onSkip}>Skip</button>
            {!active.reviewed && (
              <button type="button" className={buttonClass('ok', 'md', 'review-queue-done')} disabled={!active.en} aria-label="Looks right, next" title="Looks right, next (R)" aria-keyshortcuts="R" onClick={queue.onLooksRight}>Looks right ›<KeyHint keys="R" /></button>
            )}
          </>
        ) : (
          <>
            {hasMedia && <button type="button" className={step} aria-label={`Play line ${lineNumber(active.idx)}`} onClick={onPlay}>▶</button>}
            <button type="button" className={step} aria-label="Prev line" onClick={() => onMove(-1)}>‹</button>
            <button type="button" className={step} aria-label="Next line" onClick={() => onMove(1)}>›</button>
            {nextKind && (
              <button type="button" className="review-editbar-next" aria-label={PHONE_STEP[nextKind].label} onClick={() => onNext(nextKind)}>{PHONE_STEP[nextKind].text}</button>
            )}
            <button type="button" aria-label={`Edit line ${lineNumber(active.idx)}`} onClick={onEdit}>Edit</button>
          </>
        )}
      </div>
    </div>
  )
}
