import { usePublishedHeight } from '../../../../hooks/usePublishedHeight'

import { buttonClass } from '../../../../components/uiClasses'
import { KeyHint } from '../../../../components/KeyHint'
import { lineNumber } from '../../../../lineNumber'
import { DISCARD_WARNING } from './LineRow'
import type { ReviewLine } from '../../../../types/review'

interface Props {
  active: ReviewLine
  editing: boolean
  discardWarning?: boolean
  hasMedia: boolean
  onCancel: () => void
  onSave: () => void
  onSaveAndNext: () => void
  onPlay: () => void
  onMove: (delta: 1 | -1) => void
  onEdit: () => void
  // Simple's check queue: Skip for now and Looks right, next take the place of Prev, Next and Edit; the card's
  // English box opens the editor on a tap, as Edit did, and Play line is on the card.
  queue?: { onSkip: () => void; onLooksRight: () => void }
}

// The phone action bar for the active line.
export function PhoneEditBar({ active, editing, discardWarning, hasMedia, onCancel, onSave, onSaveAndNext, onPlay, onMove, onEdit, queue }: Props) {
  const barRef = usePublishedHeight('--editbar-h')
  return (
    <div ref={barRef} className={queue ? 'review-editbar is-queue' : 'review-editbar'} role="toolbar" aria-label="Line actions" onMouseDown={editing ? (e) => e.preventDefault() : undefined}>
      {editing ? (
        <>
          {discardWarning && <span role="status">{DISCARD_WARNING}</span>}
          <button type="button" className={buttonClass('ghost')} onClick={onCancel}>Cancel</button>
          <button type="button" className={buttonClass('secondary')} onClick={onSave}>Save</button>
          <button type="button" className={buttonClass('primary')} onClick={onSaveAndNext}>Save &amp; next</button>
        </>
      ) : (
        <>
          {hasMedia && !queue && (
            <button type="button" aria-label={`Play line ${lineNumber(active.idx)}`} onClick={onPlay}>
              ▶ #{lineNumber(active.idx)}
            </button>
          )}
          {queue ? (
            <button type="button" aria-label="Skip for now" title="Skip for now" onClick={queue.onSkip}>Skip</button>
          ) : (
            <>
              <button type="button" aria-label="Prev line" onClick={() => onMove(-1)}>‹ Prev</button>
              <button type="button" aria-label="Next line" onClick={() => onMove(1)}>Next ›</button>
            </>
          )}
          {!queue && (
            <button type="button" onClick={onEdit}>
              Edit #{lineNumber(active.idx)}
            </button>
          )}
          {queue && !active.reviewed && (
            <button type="button" className={buttonClass('ok', 'md', 'review-queue-done')} disabled={!active.en} aria-label="Looks right, next" title="Looks right, next (R)" aria-keyshortcuts="R" onClick={queue.onLooksRight}>Looks right ›<KeyHint keys="R" /></button>
          )}
        </>
      )}
    </div>
  )
}
