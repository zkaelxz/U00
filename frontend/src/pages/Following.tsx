/*
 * Tracked series (#/following): English series you read online and only track. They are not Library titles, so nothing is
 * imported or translated; each card shows where you stopped and how many new chapters there are, and opens the series.
 */
import { useMemo, useState } from 'react'

import { listNotifications, listSources, listTracked, untrackSeries } from '../api/sources'
import { ConfirmButton } from '../components/ConfirmButton'
import { EmptyState } from '../components/EmptyState'
import { ButtonLink } from '../components/Button'
import { PageShell } from '../components/PageShell'
import { RetryBanner } from '../components/RetryBanner'
import { browserStorage } from '../hooks/usePersistedState'
import { useLoad } from '../hooks/useLoad'
import { usePcOnly } from '../hooks/usePcOnly'
import { canImportSources, useSession } from '../hooks/useSession'
import { PAGE_NAMES } from '../nav/navItems'
import { routeHref } from '../router'
import { followingRows, placeLabel } from './following/followingModel'
import { FollowControls } from './following/FollowControls'
import { applyView, useFollowView } from './following/followView'
import { OnlineSegment } from './libraryNav/OnlineSegment'
import { usePhoneTrackedCount } from '../phoneTracked'
import { PhoneTracked } from './sources/PhoneTracked'
import { SearchCover } from './sources/SearchCover'
import { loadLastRead, loadReadList } from './sources/sourceReadLogic'
import './following/following.css'

export default function FollowingPage() {
  const remote = usePcOnly() === 'remote'
  const session = useSession()
  const mayMove = !remote || canImportSources(session)
  const [reloadKey, setReloadKey] = useState(0)
  const tracked = useLoad(listTracked, reloadKey)
  const notes = useLoad(listNotifications, reloadKey)
  const sources = useLoad(listSources, reloadKey)
  const rows = useMemo(() => followingRows(tracked.data ?? [], notes.data ?? [], sources.data ?? []), [tracked.data, notes.data, sources.data])
  const error = tracked.error ?? notes.error ?? sources.error
  const stale = tracked.stale || notes.stale || sources.stale
  const onPhone = usePhoneTrackedCount()
  const [view, setView] = useFollowView()
  const [searching, setSearching] = useState(false)
  const [query, setQuery] = useState('')
  const shown = useMemo(
    () => applyView(rows.map((r) => ({ ...r, started: loadLastRead(browserStorage(), r.source, r.series_id) !== null })), view, query),
    [rows, view, query],
  )
  const loading = !error && (tracked.data === null || sources.data === null)

  return (
    <PageShell width="wide" title={PAGE_NAMES.tracked} label={PAGE_NAMES.tracked} meta="English series you read online. Nothing here is translated or imported." back={<OnlineSegment current="following" />}
      actions={<FollowControls view={view} onView={setView} searching={searching} onSearching={(on) => { setSearching(on); if (!on) setQuery("") }} />}>
      {searching && <input type="search" className="input" aria-label="Search tracked series" placeholder="Search tracked series" value={query} onChange={(e) => setQuery(e.target.value)} autoFocus />}
      <RetryBanner error={error} stale={stale} what="your tracked series" onRetry={() => setReloadKey((k) => k + 1)} />
      {loading && <p className="muted">Loading…</p>}
      {!loading && !error && rows.length === 0 && onPhone === 0 && (
        <EmptyState variant="first-run" testId="following-empty" action={<ButtonLink href={routeHref({ name: 'sources' })}>Browse for a series</ButtonLink>}>
          Nothing here yet: tap the heart on an English series to track it.
        </EmptyState>
      )}
      {!loading && !error && rows.length > 0 && shown.length === 0 && (
        <EmptyState variant="filtered" testId="following-nothing" onClear={() => { setQuery(''); setView({ ...view, onlyUnread: false, onlyStarted: false }) }}>
          Nothing matches the search or filter.
        </EmptyState>
      )}
      <ul className={`following-grid mode-${view.mode}`} style={view.cols ? ({ '--following-cols': view.cols } as React.CSSProperties) : undefined} aria-label="Tracked series">
        {shown.map((r) => {
          const last = loadLastRead(browserStorage(), r.source, r.series_id)
          const place = placeLabel(last, loadReadList(browserStorage(), r.source, r.series_id), r.unread)
          return (
            <li key={r.key} className="following-card">
              <a href={routeHref({ name: 'sources', open: { source: r.source, series_id: r.series_id, title: r.title } })}>
                <SearchCover entry={{ source: r.source, series_id: r.series_id, cover_url: '' }} />
                <strong>{r.title}</strong>
                <span className="muted following-place">{place}</span>
              </a>
              {view.showUnread && r.unread > 0 && <span className="following-unread" aria-label={`${r.unread} new chapters`}>{r.unread}</span>}
              <div className="actions">
                {mayMove && <ButtonLink href={routeHref({ name: 'move-series', kind: 'tracked', source: r.source, series_id: r.series_id })} aria-label={`Move ${r.title}`}>Move…</ButtonLink>}
                <ConfirmButton label="Untrack…" verb="untrack" name={r.title} busy={false} onConfirm={() => untrackSeries(r.source, r.series_id).then(() => setReloadKey((k) => k + 1))} />
              </div>
            </li>
          )
        })}
      </ul>
      <PhoneTracked view={view} query={query} />
    </PageShell>
  )
}
