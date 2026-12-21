import { useState } from 'react'
import { useCancellableEffect } from './useCancellableEffect'

/** `stale` is true when a refetch failed but the data of an earlier success is still held. */
export type Loaded<T> = { data: T | null; error: unknown; stale: boolean }

/** The state after a load settles: a failure keeps what was already showing so a transient refetch error does not blank it. */
export function settle<T>(prev: Loaded<T>, outcome: { data: T } | { error: unknown }): Loaded<T> {
  if ('data' in outcome) return { data: outcome.data, error: null, stale: false }
  return { data: prev.data, error: outcome.error, stale: prev.data !== null }
}

// Loads once per reloadKey; a failed panel shows its own banner instead of blanking the page.
export function useLoad<T>(load: () => Promise<T>, reloadKey: number): Loaded<T> {
  const [state, setState] = useState<Loaded<T>>({ data: null, error: null, stale: false })
  useCancellableEffect((cancelled) => {
    load().then(
      (data) => !cancelled() && setState((prev) => settle(prev, { data })),
      (error: unknown) => !cancelled() && setState((prev) => settle(prev, { error })),
    )
    // load is a stable module-level function.
  }, [load, reloadKey])
  return state
}
