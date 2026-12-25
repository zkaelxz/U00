import { buttonClass } from './uiClasses'

interface Props {
  offered: boolean
  onReset: () => void
  onUndo: () => void
  size?: 'sm'
}

// "Reset to defaults" that turns into "Reset. Undo" for a few seconds. One button for both, so focus stays on it.
export function ResetButton({ offered, onReset, onUndo, size }: Props) {
  return (
    <span>
      <span role={offered ? 'status' : undefined}>{offered ? 'Reset. ' : ''}</span>
      <button type="button" className={buttonClass('ghost', size)} data-reset-undo={offered || undefined} onClick={offered ? onUndo : onReset}>
        {offered ? 'Undo' : 'Reset to defaults'}
      </button>
    </span>
  )
}
