/*
 * Sheet: a modal <dialog>. A bottom sheet on phones (≤ 640px), a centred
 * dialog on wider screens.
 *
 *   <Sheet open={open} title="Line #5" onClose={() => setOpen(false)}>...</Sheet>
 *
 * Esc, a click on the backdrop and the "Close" button all call onClose. The
 * browser keeps focus inside while it is open and returns it on close.
 */
import { useId, useRef, type ReactNode } from 'react'

import { useModalDialog } from '../hooks/useModalDialog'
import './sheet.css'

type SheetProps = {
  open: boolean
  title: string
  // Keeps the title as the dialog's accessible name without drawing it.
  hideTitle?: boolean
  // Extra class on the dialog, for a sheet that carries its own look (the phone reader's settings).
  className?: string
  onClose: () => void
  children: ReactNode
}

export function Sheet({ open, title, hideTitle, className, onClose, children }: SheetProps) {
  const ref = useModalDialog(open)
  const titleId = useId()
  // A drag that starts inside and ends on the backdrop is a click on the dialog too, and must not close it.
  const pressedOutside = useRef(false)

  return (
    <dialog
      ref={ref}
      className={className ? `sheet ${className}` : 'sheet'}
      aria-labelledby={titleId}
      onCancel={(e) => {
        e.preventDefault()
        onClose()
      }}
      onPointerDown={(e) => {
        pressedOutside.current = e.target === e.currentTarget
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget && pressedOutside.current) onClose()
      }}
    >
      {open && (
        <div className="sheet-body">
          <div className="sheet-head">
            <h2 id={titleId} className={hideTitle ? 'visually-hidden' : undefined}>{title}</h2>
            <button type="button" className="sheet-close" aria-label="Close" onClick={onClose}>
              ×
            </button>
          </div>
          {children}
        </div>
      )}
    </dialog>
  )
}
