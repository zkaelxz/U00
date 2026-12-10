/* How a Quick read run is named in the Jobs list. */
import type { QuickReadRecent, QuickReadRun } from '../../api/jobs'

export function runLabel(run: Pick<QuickReadRun, 'site' | 'chapter'>): string {
  const where = [run.site, run.chapter].filter(Boolean).join(' / ')
  return where || 'A Quick read'
}

/** "Done: 12 pages, 5 min ago" or "Stopped, 3 of 12 pages not read: Cancelled from the phone., 5 min ago". */
export function endedText(run: QuickReadRecent): string {
  const mins = Math.floor(run.ended_seconds_ago / 60)
  const ago = mins < 1 ? 'just now' : `${mins} min ago`
  if (run.status === 'done') return `Done, ${run.pages_received} pages, ${ago}`
  return `Stopped, ${run.pages_stopped} of ${run.pages_received} pages not read (${run.reason.replace(/\.$/, '')}), ${ago}`
}
