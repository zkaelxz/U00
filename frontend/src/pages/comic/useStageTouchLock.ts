// While a drawing tool is on, a touch drag on the page must paint, not scroll.
import { useEffect, type RefObject } from 'react'

// touch-action alone still lets the browser start a scroll gesture from a drag; its fling then
// swallows the next tap. React's touch handlers are passive, so cancel the drag natively.
export function useStageTouchLock(stageRef: RefObject<HTMLDivElement | null>, active: boolean, stageKey: unknown) {
  useEffect(() => {
    const stage = stageRef.current
    if (!active || !stage) return
    const stop = (e: TouchEvent) => {
      if (e.cancelable) e.preventDefault()
    }
    stage.addEventListener('touchmove', stop, { passive: false })
    return () => stage.removeEventListener('touchmove', stop)
  }, [stageRef, active, stageKey])
}
