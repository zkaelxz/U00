/* The comic editor's question before leaving a page with text that has not been applied. */
import { buttonClass } from '../../components/uiClasses'
import { draftValid } from './editorState'
import type { NumberedDraft } from './useBoxDrafts'

export function LeaveBar({ boxes, busy, onApply, onDiscard, onStay }: {
  boxes: NumberedDraft[]
  busy: boolean
  onApply: () => void
  onDiscard: () => void
  onStay: () => void
}) {
  const numbers = new Intl.ListFormat('en-GB').format(boxes.map((b) => String(b.number)))
  return (
    <div className="ce-leave" role="group" aria-label="Unapplied text">
      <span>
        {boxes.length === 1 ? `Text box ${numbers} has` : `Text boxes ${numbers} have`} text you haven&apos;t applied.
      </span>
      <button type="button" className={buttonClass('primary', 'sm')} disabled={busy || !boxes.every((b) => draftValid(b.draft))} onClick={onApply}>
        Apply
      </button>
      <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy} onClick={onDiscard}>
        Discard
      </button>
      <button type="button" className={buttonClass('secondary', 'sm')} onClick={onStay}>
        Stay
      </button>
    </div>
  )
}
