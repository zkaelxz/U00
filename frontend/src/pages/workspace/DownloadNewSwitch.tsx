import { useEffect, useState } from 'react'

import { getSourcesSettings, listTracked, setTrackedAutoImport } from '../../api/sources'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { Toggle } from '../../components/Toggle'
import type { TrackedSeries } from '../../types/sources'

/**
 * "Download new chapters" for a series that follows a site: when on, a check imports the site's new
 * chapters into this title. Shown only for a title a followed series feeds; the series' own choice wins over
 * the global Auto-import switch, and a series with no choice shows what that switch says.
 */
export function DownloadNewSwitch({ dramaId }: { dramaId: number }) {
  const [row, setRow] = useState<TrackedSeries | null>(null)
  const [globalOn, setGlobalOn] = useState(false)
  const [error, setError] = useState<unknown>(null)

  useEffect(() => {
    let off = false
    listTracked().then(
      (list) => {
        if (!off) setRow(list.find((t) => t.drama_id === dramaId) ?? null)
      },
      () => undefined,
    )
    // Only the PC may read the global switch; elsewhere a series with no choice shows as off.
    getSourcesSettings().then((s) => !off && setGlobalOn(!!s.auto_queue_new_chapters), () => undefined)
    return () => {
      off = true
    }
  }, [dramaId])

  if (!row) return null
  const on = row.auto_import ?? globalOn
  const change = (next: boolean) => {
    setError(null)
    setTrackedAutoImport(row.source, row.series_id, next).then(
      (list) => setRow(list.find((t) => t.source === row.source && t.series_id === row.series_id) ?? row),
      (e: unknown) => setError(e),
    )
  }
  return (
    <div className="series-download">
      <Field label="Download new chapters" help="When the site has new chapters, the next check adds them to this title by itself. Off still lists them under Updates.">
        <Toggle checked={on} onChange={change} />
      </Field>
      <ErrorBanner error={error} onDismiss={() => setError(null)} describe={{ serverText: true }} />
    </div>
  )
}
