/** Runs a card's estimate by itself once its choices stop changing, only while its pane is on screen. */
import { useContext, useEffect, useState } from 'react'

import { FlatPaneContext } from '../../components/flatPane'

const DELAY_MS = 600

/**
 * `key` stands for the whole selection. `run` returns false when the estimate failed, so the same
 * selection isn't retried in a loop; the card stays mounted under its hidden tab, so a hidden pane never asks.
 */
export function useAutoEstimate(wanted: boolean, key: string, run: () => Promise<boolean>) {
  const onScreen = useContext(FlatPaneContext)?.showing ?? true
  const [failedKey, setFailedKey] = useState<string | null>(null)
  const active = wanted && onScreen && failedKey !== key
  useEffect(() => {
    if (!active) return
    const timer = window.setTimeout(() => {
      void run().then((ok) => {
        if (!ok) setFailedKey(key)
      })
    }, DELAY_MS)
    return () => window.clearTimeout(timer)
    // `run` is a new closure every render; the key stands for the selection it was made for.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, key])
}
