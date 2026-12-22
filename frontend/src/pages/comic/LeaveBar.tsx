/* The comic editor's question before leaving a box whose text has not been applied. */
import { buttonClass } from '../../components/uiClasses'

export function LeaveBar({ canApply, busy, onApply, onDiscard, onStay }: {
  canApply: boolean
  busy: boolean
  onApply: () => void
  onDiscard: () => void
  onStay: () => void
}) {
  return (
    <div className="ce-leave" role="group" aria-label="Unapplied text">
      <span>This box has text you haven&apos;t applied.</span>
      <button type="button" className={buttonClass('primary', 'sm')} disabled={!canApply} onClick={onApply}>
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
