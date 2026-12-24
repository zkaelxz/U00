import { useEffect, useRef } from 'react'
import { useLatest } from './useLatest'

/**
 * Runs `save(value)` once `value` has stayed put for `delayMs`. Leaving
 * (unmount) with a save still waiting runs it at once with `leaving` set, so
 * the caller can send it in a way that outlives the page; a null value saves nothing.
 * `since` is when the value was set. A device that sleeps holds the timer back, so the
 * time the save runs can be hours later.
 * `value` must keep its identity between renders (memoise an object).
 */
export function useDelayedSave<T>(value: T | null, delayMs: number, save: (value: T, leaving: boolean, since: number) => void) {
  const saveRef = useLatest(save)
  const waiting = useRef<{ value: T; since: number } | null>(null)
  useEffect(() => {
    if (value === null) {
      // The pending value was withdrawn; unmount must not save it after all.
      waiting.current = null
      return
    }
    const since = Date.now()
    waiting.current = { value, since }
    const t = setTimeout(() => {
      waiting.current = null
      saveRef.current(value, false, since)
    }, delayMs)
    return () => clearTimeout(t)
  }, [value, delayMs, saveRef])
  useEffect(
    () => () => {
      const held = waiting.current
      waiting.current = null
      if (held !== null) saveRef.current(held.value, true, held.since)
    },
    [saveRef],
  )
}
