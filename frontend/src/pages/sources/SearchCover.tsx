import { useEffect, useState } from 'react'

import { searchCoverUrl } from '../../api/sources'
import { phoneCoverSrc, type PhoneCoverEntry } from '../../phoneCovers'
import { coverStep } from './coverStep'

const RETRY_AFTER_MS = 4000

/** A result's cover, loaded through the app (never the site's address). Retried after a failure (see coverStep): the PC
 *  fetches covers one by one, so a cover that timed out while queued loads on a later ask. */
export function SearchCover({ entry }: { entry: (PhoneCoverEntry & { series_id: string }) | undefined }) {
  const [failures, setFailures] = useState(0)
  useEffect(() => {
    if (failures % 2 !== 1) return
    const id = window.setTimeout(() => setFailures(failures + 1), RETRY_AFTER_MS)
    return () => window.clearTimeout(id)
  }, [failures])
  if (!entry) return null
  const step = coverStep(searchCoverUrl(entry.source, entry.series_id), failures, phoneCoverSrc(entry))
  if (!step) return null
  if (step === 'waiting') return <span className="source-cover" aria-hidden="true" />
  return <img className="source-cover" src={step.src} alt="" loading="lazy" decoding="async" onError={() => setFailures(failures + 1)} />
}
