import { useCallback, useEffect, useRef, useState } from 'react'

const RESET_UNDO_MS = 8000

/**
 * A reset that can be taken back for a few seconds. `reset` runs the reset and
 * keeps `restore` in memory only; nothing is stored, so a reload forgets it.
 */
export function useResetUndo() {
  const [restore, setRestore] = useState<(() => void) | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const clear = useCallback(() => {
    if (timer.current) clearTimeout(timer.current)
    timer.current = null
    setRestore(null)
  }, [])

  const reset = useCallback((apply: () => void, undo: () => void) => {
    apply()
    if (timer.current) clearTimeout(timer.current)
    setRestore(() => undo)
    // Not taken away from under the focus: it waits until that has moved on.
    const expire = () => {
      if (document.activeElement?.hasAttribute('data-reset-undo')) timer.current = setTimeout(expire, 1000)
      else clear()
    }
    timer.current = setTimeout(expire, RESET_UNDO_MS)
  }, [clear])

  const undo = useCallback(() => {
    restore?.()
    clear()
  }, [restore, clear])

  useEffect(() => () => { if (timer.current) clearTimeout(timer.current) }, [])

  return { offered: restore !== null, reset, undo }
}
