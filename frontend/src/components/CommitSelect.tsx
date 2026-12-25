// A <select> whose choice acts at once: arrow keys only move the choice, and Enter or Apply carries it out.
import { useRef, useState, type KeyboardEvent, type SelectHTMLAttributes } from 'react'

import { buttonClass } from './uiClasses'

type Props = Omit<SelectHTMLAttributes<HTMLSelectElement>, 'onChange' | 'value'> & {
  value: string
  onCommit: (value: string) => void
}

const BROWSE_KEYS = new Set(['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Home', 'End', 'PageUp', 'PageDown'])

// A closed select changes its value on each of these (and on a typed letter); an open list sends the page no keys.
const movesChoice = (e: KeyboardEvent) => !e.altKey && !e.ctrlKey && !e.metaKey && (BROWSE_KEYS.has(e.key) || (e.key.length === 1 && e.key !== ' '))

export function CommitSelect({ value, onCommit, children, disabled, ...rest }: Props) {
  const [draft, setDraft] = useState<string | null>(null)
  const byKeys = useRef(false)
  const ref = useRef<HTMLSelectElement>(null)
  const commit = () => {
    if (draft === null) return
    setDraft(null)
    // Apply goes away with the draft and must not take the focus with it.
    ref.current?.focus()
    onCommit(draft)
  }
  return (
    <>
      <select
        {...rest}
        ref={ref}
        disabled={disabled}
        value={draft ?? value}
        onPointerDown={() => { byKeys.current = false }}
        onKeyDown={(e) => {
          if (draft !== null && e.key === 'Enter') {
            e.preventDefault()
            commit()
          } else if (draft !== null && e.key === 'Escape') {
            // Not also the sheet around it.
            e.preventDefault()
            e.stopPropagation()
            setDraft(null)
          } else byKeys.current = movesChoice(e)
        }}
        // A change with no key down (assistive tech, a picker) is a pick.
        onKeyUp={() => { byKeys.current = false }}
        onChange={(e) => {
          const next = e.target.value
          if (byKeys.current) setDraft(next === value ? null : next)
          else {
            setDraft(null)
            onCommit(next)
          }
        }}
      >
        {children}
      </select>
      {draft !== null && !disabled && <button type="button" className={buttonClass('secondary', 'sm')} onClick={commit}>Apply</button>}
    </>
  )
}
