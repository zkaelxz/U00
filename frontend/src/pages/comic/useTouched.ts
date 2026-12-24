/* Whether anyone has touched the page yet: until then a scroll is only the layout settling, not someone reading on. */
import { useEffect, useRef, type RefObject } from 'react'

export function useTouched(): RefObject<boolean> {
  const touched = useRef(false)
  useEffect(() => {
    const stop = new AbortController()
    const mark = () => {
      touched.current = true
      stop.abort()
    }
    // In the capture phase, so it is known before the reader acts on the same press.
    for (const type of ['pointerdown', 'wheel', 'keydown']) window.addEventListener(type, mark, { capture: true, passive: true, signal: stop.signal })
    return () => stop.abort()
  }, [])
  return touched
}
