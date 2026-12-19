/*
 * RowMenu: a "⋯" menu for actions needed less often (the end of a list row, a toolbar's More ▾).
 * A plain details element, so it works without script; it closes on a click outside it and on Escape, from the ⋯ or
 * from inside the menu, and Escape puts focus back on the ⋯. A control inside that uses Escape itself (a Delete
 * waiting for its second press) stops it from reaching the menu.
 */
import { useEffect, useRef, useState, type ReactNode } from 'react'

interface Props {
  label: string
  // What the button shows; the label stays its accessible name.
  summary?: ReactNode
  className?: string
  // Children can take `close`, for an item that does its job and should not leave the menu over the page.
  children: ReactNode | ((close: () => void) => ReactNode)
}

export function RowMenu({ label, summary = '⋯', className, children }: Props) {
  const ref = useRef<HTMLDetailsElement>(null)
  const [open, setOpen] = useState(false)
  const close = () => {
    if (ref.current) ref.current.open = false
  }
  useEffect(() => {
    if (!open) return
    const onPointer = (e: PointerEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) ref.current.open = false
    }
    document.addEventListener('pointerdown', onPointer)
    return () => document.removeEventListener('pointerdown', onPointer)
  }, [open])
  return (
    <details
      ref={ref}
      className={className ? `row-menu ${className}` : 'row-menu'}
      onToggle={(e) => setOpen(e.currentTarget.open)}
      onKeyDown={(e) => {
        if (e.key !== 'Escape' || !ref.current?.open) return
        e.preventDefault()
        e.stopPropagation()
        close()
        ref.current.querySelector('summary')?.focus()
      }}
    >
      <summary aria-label={label} title={label}>{summary}</summary>
      <div className="row-menu-body">{typeof children === 'function' ? children(close) : children}</div>
    </details>
  )
}
