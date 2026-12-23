/*
 * useAction: one button's request (a save, a lookup, an AI tool) with its busy
 * state and error. The last call's arguments are remembered so "Try again"
 * can repeat it.
 */
import { useCallback, useRef, useState } from 'react'
import { useLatest } from './useLatest'

export interface Action<A extends unknown[]> {
  run: (...args: A) => Promise<void>
  retry: () => void
  busy: boolean
  error: unknown
  clearError: () => void
}

export function useAction<A extends unknown[]>(fn: (...args: A) => Promise<void>): Action<A> {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const last = useRef<A | null>(null)
  // `busy` only disables the button on the next render, so a fast second tap
  // would send the request twice without this.
  const inFlight = useRef(false)
  const fnRef = useLatest(fn)

  const run = useCallback(async (...args: A) => {
    if (inFlight.current) return
    inFlight.current = true
    last.current = args
    setBusy(true)
    setError(null)
    try {
      await fnRef.current(...args)
    } catch (e) {
      setError(e)
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }, [fnRef])
  const retry = useCallback(() => {
    if (last.current) void run(...last.current)
  }, [run])
  const clearError = useCallback(() => setError(null), [])
  return { run, retry, busy, error, clearError }
}
