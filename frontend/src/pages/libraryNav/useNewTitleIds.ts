// The Library ids of followed series that have unseen chapters, for the "New chapters" chip.
import { useEffect, useState } from 'react'

import { listNotifications, listTracked } from '../../api/sources'

export function useNewTitleIds(enabled: boolean): ReadonlySet<number> {
  const [ids, setIds] = useState<ReadonlySet<number>>(new Set())
  useEffect(() => {
    if (!enabled) return undefined
    let live = true
    // A viewer without the Sources right gets a refusal; the chip is then simply absent.
    Promise.all([listNotifications(), listTracked()]).then(([notes, tracked]) => {
      const fresh = new Set(notes.filter((n) => !n.dismissed).map((n) => `${n.source}:${n.series_id}`))
      const found = new Set<number>()
      for (const t of tracked) if (t.drama_id != null && fresh.has(`${t.source}:${t.series_id}`)) found.add(t.drama_id)
      if (live) setIds(found)
    }, () => undefined)
    return () => { live = false }
  }, [enabled])
  return ids
}
