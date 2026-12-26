/*
 * Tracked series (#/following): every series tracked for new chapters, in up to three groups: those linked to a Library
 * title, those only read online, and those kept on this phone. A card opens the series and its Options sheet holds the
 * settings: where new chapters go, saving as CBZ, moving to another site, and Untrack.
 */
import { useEffect, useMemo, useRef, useState } from 'react'

import { getSourcesSettings, listMigrations, listNotifications, listSources, listTracked } from '../api/sources'
import { ButtonLink } from '../components/Button'
import { EmptyState } from '../components/EmptyState'
import { PageShell } from '../components/PageShell'
import { RetryBanner } from '../components/RetryBanner'
import { useLoad } from '../hooks/useLoad'
import { browserStorage } from '../hooks/usePersistedState'
import { usePcOnly } from '../hooks/usePcOnly'
import { canImportSources, canReadSettings, useSession } from '../hooks/useSession'
import { PAGE_NAMES } from '../nav/navItems'
import { routeHref } from '../router'
import type { SourcesSettings, TrackedSeries } from '../types/sources'
import { FollowControls } from './following/FollowControls'
import { FollowCard, FollowGroup } from './following/FollowGroup'
import { FollowOptionsSheet } from './following/FollowOptionsSheet'
import { cardAfter, cardId, followingRows, followMeta, followStatus, placeLabel, type FollowingRow } from './following/followingModel'
import { applyView, useFollowView, type FollowMode } from './following/followView'
import { OnlineSegment } from './libraryNav/OnlineSegment'
import { PhoneTracked } from './sources/PhoneTracked'
import { SearchCover } from './sources/SearchCover'
import { canReadInApp, loadLastRead, loadReadList, saveReadInfo, sourceReadHref } from './sources/sourceReadLogic'
import { usePhoneRows } from './sources/usePhoneRows'
import './following/following.css'

const noSettings = (): Promise<SourcesSettings | null> => Promise.resolve(null)

export default function FollowingPage() {
  const remote = usePcOnly() === 'remote'
  const session = useSession()
  const canAct = !remote || canImportSources(session)
  const [reloadKey, setReloadKey] = useState(0)
  const reload = () => setReloadKey((k) => k + 1)
  const loaded = useLoad(listTracked, reloadKey)
  const notes = useLoad(listNotifications, reloadKey)
  const sources = useLoad(listSources, reloadKey)
  const moves = useLoad(listMigrations, reloadKey)
  const settings = useLoad(canReadSettings(session) ? getSourcesSettings : noSettings, reloadKey)
  // A change answers with the whole list, which stands until the next load.
  const [answer, setAnswer] = useState<{ after: TrackedSeries[] | null; list: TrackedSeries[] } | null>(null)
  const tracked = answer && answer.after === loaded.data ? answer.list : loaded.data
  const take = (list: TrackedSeries[]) => setAnswer({ after: loaded.data, list })
  const { linked, online } = useMemo(() => followingRows(tracked ?? [], notes.data ?? []), [tracked, notes.data])
  const phone = usePhoneRows()
  const [view, setView] = useFollowView()
  const [searching, setSearching] = useState(false)
  const [query, setQuery] = useState('')
  const [shownLinked, shownOnline] = useMemo(() => {
    const show = (rows: FollowingRow[]) =>
      applyView(rows.map((r) => ({ ...r, started: loadLastRead(browserStorage(), r.series.source, r.series.series_id) !== null })), view, query)
    return [show(linked), show(online)]
  }, [linked, online, view, query])
  const shownPhone = applyView(phone.rows, view, query)

  const [optionsFor, setOptionsFor] = useState<string | null>(null)
  const [stopped, setStopped] = useState<string | null>(null)
  const status = useRef<HTMLParagraphElement>(null)
  // What takes the focus once the sheet has closed. The card it was opened from may be gone, or redrawn in another group.
  const focusNext = useRef<{ card: string | null; part: string } | null>(null)
  useEffect(() => {
    const next = focusNext.current
    if (!next) return
    focusNext.current = null
    const card = next.card === null ? null : document.getElementById(cardId(next.card))
    ;(card?.querySelector<HTMLElement>(next.part) ?? status.current)?.focus()
  })
  const closeOptions = () => {
    focusNext.current = { card: optionsFor, part: '.following-options' }
    setOptionsFor(null)
  }
  const untracked = (row: { key: string; title: string }) => {
    const cards = [...shownLinked, ...shownOnline, ...shownPhone].map((r) => r.key)
    focusNext.current = { card: cardAfter(cards, row.key), part: '.following-open' }
    setStopped(row.title)
    setOptionsFor(null)
  }

  const all = [...linked, ...online, ...phone.rows]
  const none = all.length === 0
  const loading = tracked === null && !loaded.error
  const site = (name: string) => sources.data?.find((s) => s.name === name)?.display_name ?? name
  const autoImport = settings.data?.auto_queue_new_chapters ?? null
  const card = (r: FollowingRow) => {
    const { source, series_id } = r.series
    const last = loadLastRead(browserStorage(), source, series_id)
    const state = followStatus(r.series, autoImport)
    return (
      <FollowCard
        key={r.key} row={r} view={view} onOptions={() => setOptionsFor(r.key)}
        link={{ href: routeHref({ name: 'sources', open: { source, series_id, title: r.title } }) }}
        cover={<SearchCover entry={{ source, series_id, cover_url: '' }} />}
        resume={last && canReadInApp(source) && (
          <a
            className="following-continue" href={sourceReadHref(source, series_id, last.chapter, last.page)} aria-label={`Continue ${r.title}`}
            onClick={() => saveReadInfo(browserStorage(), source, series_id, { title: r.title, site: site(source) })}
          >▶</a>
        )}
      >
        <span className="muted following-place">{site(source)}</span>
        <span className={`${state.warn ? 'warn' : 'muted'} following-place`}>{state.text}</span>
        {last && <span className="muted following-place">{placeLabel(last, loadReadList(browserStorage(), source, series_id))}</span>}
      </FollowCard>
    )
  }

  return (
    <PageShell
      width="wide" title={PAGE_NAMES.tracked} label={PAGE_NAMES.tracked} back={<OnlineSegment current="following" />}
      meta={tracked === null ? '\u00a0' : followMeta(all.length, notes.data === null ? null : all.filter((r) => r.unread > 0).length)}
      actions={<FollowControls view={view} onView={setView} searching={searching} onSearching={(on) => { setSearching(on); if (!on) setQuery('') }} />}
    >
      <p role="status" tabIndex={-1} ref={status} className={stopped ? 'muted' : 'visually-hidden'}>{stopped && `Stopped tracking ${stopped}.`}</p>
      {searching && <input type="search" className="input" aria-label="Search tracked series" placeholder="Search tracked series" value={query} onChange={(e) => setQuery(e.target.value)} autoFocus />}
      <RetryBanner error={loaded.error} stale={loaded.stale} what="your tracked series" onRetry={reload} />
      {!loaded.error && <RetryBanner error={notes.error} stale={notes.stale} text="New-chapter counts couldn't be loaded." onRetry={reload} />}
      {loading && <LoadingCards mode={view.mode} />}
      {tracked !== null && none && (
        <EmptyState variant="first-run" testId="following-empty" action={<ButtonLink href={routeHref({ name: 'sources' })}>Browse for a series</ButtonLink>}>
          Nothing here yet. In {PAGE_NAMES.browse}, track a series or add it to your Library.
        </EmptyState>
      )}
      {!none && !phone.open && shownLinked.length + shownOnline.length + shownPhone.length === 0 && (
        <EmptyState variant="filtered" testId="following-nothing" onClear={() => { setQuery(''); setView({ ...view, onlyUnread: false, onlyStarted: false }) }}>
          Nothing matches the search or filter.
        </EmptyState>
      )}
      <FollowGroup title="Linked to your Library" items={shownLinked} view={view} query={query} card={card} />
      <FollowGroup title="Online only" items={shownOnline} view={view} query={query} card={card} />
      <PhoneTracked
        phone={phone} shown={shownPhone} view={view} query={query} onUntracked={untracked}
        optionsFor={phone.rows.find((r) => r.key === optionsFor) ?? null} onOptions={(key) => (key === null ? closeOptions() : setOptionsFor(key))}
      />
      <FollowOptionsSheet
        row={[...linked, ...online].find((r) => r.key === optionsFor) ?? null}
        sources={sources.data} sitesFailed={!!sources.error && sources.data === null} moves={moves.data ?? []} canAct={canAct}
        onClose={closeOptions} onTracked={take}
        onUntracked={(row, list) => { take(list); untracked(row) }}
        onUndone={(move, list) => {
          take(list)
          focusNext.current = { card: `${move.old_source}:${move.old_series_id}`, part: '.following-options' }
          setOptionsFor(null)
          reload()
        }}
      />
    </PageShell>
  )
}

function LoadingCards({ mode }: { mode: FollowMode }) {
  return (
    <div role="status" aria-busy="true">
      <span className="visually-hidden">Loading your tracked series</span>
      <ul className={`following-grid mode-${mode}`} aria-hidden="true">
        {Array.from({ length: 6 }, (_, i) => (
          <li key={i} className="following-card">
            <span className="following-open"><span className="following-cover" /><span className="skeleton-line" /><span className="skeleton-line short" /></span>
          </li>
        ))}
      </ul>
    </div>
  )
}
