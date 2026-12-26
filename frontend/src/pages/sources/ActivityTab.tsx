import { ErrorBanner } from '../../components/ErrorBanner'
import { emptyTabMessage } from './manageTabs'
import { RecentExtractions } from './RecentExtractions'
import { useExtractions } from './useExtractions'

/** What Baihe did with pasted links. With nothing to list, the tab says so instead of showing an empty panel. */
export function ActivityTab({ reloadKey, pageFailed }: { reloadKey: number; pageFailed: boolean }) {
  const x = useExtractions(reloadKey)
  if (x.rows && x.rows.length > 0) return <RecentExtractions {...x} rows={x.rows} />
  if (x.error && !pageFailed) return <ErrorBanner error={x.error} onDismiss={x.clearError} />
  return <p className="muted">{x.rows ? emptyTabMessage('activity') : x.error ? null : 'Loading…'}</p>
}
