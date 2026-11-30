/*
 * RowMenu: the "⋯" menu at the end of a list row, for the actions a row needs less often.
 * A plain details element, so it works without script; it closes on a click outside it and on Escape pressed on
 * the ⋯ itself (Escape inside the menu belongs to the control being used, such as a Delete that is waiting for its second press).
 */
import { useEffect, useRef, useState, type ReactNode } from 'react'

export function RowMenu({ label, children }: { label: string; children: ReactNode }) {
  const ref = useRef<HTMLDetailsElement>(null)
  const [open, setOpen] = useState(false)
  useEffect(() => {
    if (!open) return
    const close = () => {
      if (ref.current) ref.current.open = false
    }
    const onPointer = (e: PointerEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) close()
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.target !== ref.current?.querySelector('summary')) return
      close()
    }
    document.addEventListener('pointerdown', onPointer)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('pointerdown', onPointer)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])
  return (
    <details ref={ref} className="row-menu" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary aria-label={label} title={label}>⋯</summary>
      <div className="row-menu-body">{children}</div>
    </details>
  )
}
