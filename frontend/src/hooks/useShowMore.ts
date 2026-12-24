/** Page-size state for lists that grow in steps ("Show more"). */
import { useState } from 'react'

export const SHOW_MORE_STEP = 50

export type Shown = { key: string | number; limit: number }

/** The page size is reset by giving the list a new `resetKey` (a filter or a new load), so a shorter list is not left
 *  showing a long page it never asked for. `kept` brings an earlier page size back, once its key matches again. */
export function useShowMore(resetKey: string | number = '', step = SHOW_MORE_STEP, kept?: { read: () => Shown | undefined; write: (shown: Shown) => void }) {
  const [state, setState] = useState<Shown>(() => kept?.read() ?? { key: resetKey, limit: step })
  const limit = state.key === resetKey ? state.limit : step
  return {
    limit,
    more: () => {
      const next = { key: resetKey, limit: limit + step }
      setState(next)
      kept?.write(next)
    },
  }
}
