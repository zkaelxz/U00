import { useState } from 'react'

import { searchCoverUrl } from '../../api/sources'

/** A result's cover, loaded through the app (never the site's address); a missing one leaves no gap. */
export function SearchCover({ entry }: { entry: { source: string; series_id: string; cover_url: string } | undefined }) {
  const [broken, setBroken] = useState(false)
  if (!entry || broken) return null
  return <img className="source-cover" src={searchCoverUrl(entry.source, entry.series_id)} alt="" loading="lazy" decoding="async" onError={() => setBroken(true)} />
}
