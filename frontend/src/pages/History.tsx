/*
 * History (#/history): the titles you opened, newest first, under day headings. It is the old Library tools > Reading
 * history moved out: one row per stretch of reading in a title, with where you stopped and Resume. Clear history is the
 * PC's, and keeps where you left off in each title (the Continue shelf).
 */
import { useEffect, useState } from 'react'

import { api } from '../api/client'
import { clearReadingHistory, getHistory } from '../api/library'
import { Badge } from '../components/Badge'
import { ButtonLink } from '../components/Button'
import { ConfirmButton } from '../components/ConfirmButton'
import { EmptyState } from '../components/EmptyState'
import { ErrorBanner } from '../components/ErrorBanner'
import { PageShell } from '../components/PageShell'
import { RetryBanner } from '../components/RetryBanner'
import { Paged } from '../components/ShowMore'
import { dramaName, historyAction, parseTime } from '../components/libraryView'
import { useLoad } from '../hooks/useLoad'
import { usePcOnly } from '../hooks/usePcOnly'
import { groupHistory } from './libraryForm'
import { PAGE_NAMES } from '../nav/navItems'
import { routeHref } from '../router'
import { LibrarySegment } from './libraryNav/LibrarySegment'
import { dayHeading } from './updates/updatesModel'
import './history/history.css'

const clock = (iso: string) => new Date(parseTime(iso)).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })

export default function HistoryPage() {
  const pc = usePcOnly()
  const [reloadKey, setReloadKey] = useState(0)
  const history = useLoad(getHistory, reloadKey)
  const [kinds, setKinds] = useState<ReadonlyMap<number, { media_type: string | null; content_mode: string | null; original_media?: 'video' | 'audio' | null }>>(new Map())
  const [search, setSearch] = useState('')
  const [busy, setBusy] = useState(false)
  const [clearError, setClearError] = useState<unknown>(null)

  // The history list has no media type, so Resume reads it from the library list; a failed read leaves the text reader.
  useEffect(() => {
    api.listDramas({ progress: 'false' }).then(
      (r) => setKinds(new Map(r.items.map((d) => [d.id, { media_type: d.media_type, content_mode: d.content_mode, original_media: d.original_media }]))),
      () => undefined,
    )
  }, [reloadKey])

  const needle = search.trim().toLowerCase()
  const rows = (history.data ? groupHistory(history.data.items) : []).filter(({ entry: h }) =>
    !needle || dramaName({ ...h, id: h.drama_id }).toLowerCase().includes(needle) || (h.title_zh ?? '').toLowerCase().includes(needle))
  // Rows come newest first, so a day's rows are one run.
  const days: { heading: string; rows: typeof rows }[] = []
  for (const row of rows) {
    const heading = row.entry.accessed_at ? dayHeading(parseTime(row.entry.accessed_at) / 1000) : 'Earlier'
    const last = days[days.length - 1]
    if (last?.heading === heading) last.rows.push(row)
    else days.push({ heading, rows: [row] })
  }

  function clear() {
    setBusy(true)
    setClearError(null)
    clearReadingHistory().then(
      () => { setBusy(false); setReloadKey((k) => k + 1) },
      (e: unknown) => { setBusy(false); setClearError(e) },
    )
  }

  return (
    <PageShell width="wide" title={PAGE_NAMES.history} label={PAGE_NAMES.history} meta="Every title you opened, newest first." back={<LibrarySegment current="history" />}>
      <RetryBanner error={history.error} stale={history.stale} what="your history" onRetry={() => setReloadKey((k) => k + 1)} />
      {history.data && history.data.items.length > 0 && (
        <input type="search" className="history-search" aria-label="Search history" placeholder="Search history" value={search} maxLength={200} onChange={(e) => setSearch(e.target.value)} />
      )}
      {history.data && history.data.items.length === 0 && (
        <EmptyState variant="first-run" testId="history-empty" action={<ButtonLink href={routeHref({ name: 'library' })}>Go to Library</ButtonLink>}>
          Nothing here yet: titles show up as you read them.
        </EmptyState>
      )}
      {history.data && history.data.items.length > 0 && rows.length === 0 && (
        <EmptyState variant="filtered" onClear={() => setSearch('')}>No title in your history matches that.</EmptyState>
      )}
      {rows.length > 0 && (
        <Paged items={days.flatMap((d) => d.rows.map((r) => ({ heading: d.heading, row: r })))} resetKey={needle} testId="history-more">
          {(visible) => {
            const shown: { heading: string; rows: typeof rows }[] = []
            for (const { heading, row } of visible) {
              const last = shown[shown.length - 1]
              if (last?.heading === heading) last.rows.push(row)
              else shown.push({ heading, rows: [row] })
            }
            return shown.map((d) => (
              <section key={d.heading} className="history-day" aria-label={d.heading}>
                <h2 className="history-day-title">{d.heading}</h2>
                <ul className="history-list" aria-label={`Reading history, ${d.heading}`}>
                  {d.rows.map(({ entry: h, count }) => {
                    const action = historyAction(h.drama_id, kinds)
                    return (
                    <li key={`${h.drama_id}-${h.accessed_at}`} className="history-row">
                      <span className="history-main">
                        <span className="history-read">{dramaName({ ...h, id: h.drama_id })}</span>
                        <span className="muted">
                          {h.percent_complete != null && `${Math.round(h.percent_complete)}%`}
                          {h.percent_complete != null && h.accessed_at && ' · '}
                          {h.accessed_at && clock(h.accessed_at)}
                        </span>
                      </span>
                      {count > 1 && <Badge>×{count}</Badge>}
                      <ButtonLink variant="secondary" size="sm" href={action.href} aria-label={`${action.label} ${dramaName({ ...h, id: h.drama_id })}`}>{action.label}</ButtonLink>
                    </li>
                    )
                  })}
                </ul>
              </section>
            ))
          }}
        </Paged>
      )}
      {!history.data && !history.error && <p className="muted" role="status">Loading…</p>}
      {pc !== 'remote' && history.data && history.data.items.length > 0 && (
        <>
          <div className="actions">
            <ConfirmButton name="reading history" label="Clear history…" ariaLabel="Clear reading history" verb="clear" busy={busy} onConfirm={clear} />
          </div>
          <p className="muted">Where you left off in each title is kept.</p>
          <ErrorBanner error={clearError} describe={{ pcOnly: true }} onDismiss={() => setClearError(null)} />
        </>
      )}
    </PageShell>
  )
}
