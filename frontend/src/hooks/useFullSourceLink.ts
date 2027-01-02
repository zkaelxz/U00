import { useState } from 'react'

import { getSourceLink } from '../api/library'
import { safeHref } from '../safeHref'
import { useCancellableEffect } from './useCancellableEffect'
import { usePcOnly } from './usePcOnly'

/** A title's saved link with its query (a YouTube video id lives there) for the main PC, else the cleaned one every
 *  device gets. The full link comes from the PC-only route and stays in this hook's state, never in the title's data. */
export function useFullSourceLink(dramaId: number, cleaned: string | null | undefined): string {
  const pc = usePcOnly()
  const [full, setFull] = useState<{ id: number; cleaned: string; url: string } | null>(null)
  useCancellableEffect((cancelled) => {
    if (pc !== 'local' || !cleaned) return
    getSourceLink(dramaId).then(
      (r) => !cancelled() && setFull({ id: dramaId, cleaned, url: safeHref(r.url) ?? cleaned }),
      () => undefined,
    )
  }, [pc, dramaId, cleaned])
  return full && full.id === dramaId && full.cleaned === cleaned ? full.url : (cleaned ?? '')
}
