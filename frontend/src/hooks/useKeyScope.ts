/** Where a page's single-key shortcuts apply: only while the person is working in the given parts of it. */
import { useCallback, useEffect, useRef } from 'react'

export function useKeyScope(selector: string): {
  inScope: (target: EventTarget | null) => boolean
  /** For a key that steps through the lines without moving focus: the person is working in them now. */
  enter: () => void
} {
  // Focus falls to the page when the row or button holding it is redrawn; keys still belong where the person was.
  const lastInside = useRef(false)
  useEffect(() => {
    const note = (e: Event) => {
      lastInside.current = !!(e.target as Element | null)?.closest?.(selector)
    }
    document.addEventListener('focusin', note, true)
    document.addEventListener('pointerdown', note, true)
    return () => {
      document.removeEventListener('focusin', note, true)
      document.removeEventListener('pointerdown', note, true)
    }
  }, [selector])
  const inScope = useCallback((target: EventTarget | null) => {
    if (target === document.body) return lastInside.current
    return !!(target as Element | null)?.closest?.(selector)
  }, [selector])
  const enter = useCallback(() => {
    lastInside.current = true
  }, [])
  return { inScope, enter }
}
