/*
 * Updates (#/updates): everything new in one list, newest first, under day headings. New chapters of tracked series
 * and the viewer's followed Live channels that are live or scheduled, then the tracked series with nothing new (Up to
 * date). A chapter row opens its series (the title and Read), and Dismiss hides it with an Undo; Check now looks for
 * new chapters. Away from the PC there is no Check now.
 * The tracked series themselves are on Following.tsx.
 */
import { useCallback, useEffect, useRef, useState } from 'react'

import { listFollows } from '../api/liveFollows'
import { CHECK_JOB_ID, dismissNotification, listNotifications, listSources, listTracked, restoreNotification, startCheckNow } from '../api/sources'
import { featureOn } from '../api/features'
import { Badge } from '../components/Badge'
import { ButtonLink } from '../components/Button'
import { ErrorBanner } from '../components/ErrorBanner'
import { EmptyState } from '../components/EmptyState'
import { PageShell } from '../components/PageShell'
import { RetryBanner } from '../components/RetryBanner'
import { Section } from '../components/Section'
import { Paged } from '../components/ShowMore'
import { buttonClass } from '../components/uiClasses'
import { useFeatures } from '../hooks/useFeatures'
import { latestOnly } from '../hooks/latestOnly'
import { useHolds } from '../hooks/useHolds'
import { usePcOnly } from '../hooks/usePcOnly'
import { canImportSources, useSession } from '../hooks/useSession'
import { PAGE_NAMES } from '../nav/navItems'
import { routeHref } from '../router'
import type { LiveFollow } from '../types/live'
import type { CheckResult, SourceNotification, SourceSummary, TrackedSeries } from '../types/sources'
import { AutoImportLine } from './sources/AutoImportLine'
import { SearchCover } from './sources/SearchCover'
import { ago, isoTime, kindOf, sourceProgressPercent } from './sources/sourcesFormat'
import { checkSummary } from './sources/sourcesSettings'
import { useSourcesJob } from './sources/useSourcesJob'
import { sourcesHref } from './sources/manageTabs'
import { browserStorage } from '../hooks/usePersistedState'
import { canReadInApp, loadLastRead, loadReadList, saveReadInfo, sourceReadHref } from './sources/sourceReadLogic'
import { placeLabel } from './following/followingModel'
import { OnlineSegment } from './libraryNav/OnlineSegment'
import {
  UPDATE_FILTERS, buildUpdates, filterUpdates, groupByDay, upToDateRows, withNewText, type UpdateFilter, type UpdateItem, type UpToDateRow,
} from './updates/updatesModel'
import './updates/updates.css'

type Loaded = { notifications: SourceNotification[]; tracked: TrackedSeries[]; sources: SourceSummary[]; follows: LiveFollow[] }

function startsText(at: number | null): string {
  if (at === null) return ''
  return ` · starts ${new Date(at * 1000).toLocaleString(undefined, { weekday: 'short', hour: '2-digit', minute: '2-digit' })}`
}

/** Where this browser stopped reading the series, as "Chapter 12 · page 4", or null. */
function placeOf(series: { source: string; series_id: string }): { label: string; chapter: string; page: number } | null {
  const last = loadLastRead(browserStorage(), series.source, series.series_id)
  return last && { label: placeLabel(last, loadReadList(browserStorage(), series.source, series.series_id)), chapter: last.chapter, page: last.page }
}

function Row({ item, busy, onDismiss }: { item: UpdateItem; busy: boolean; onDismiss: (item: UpdateItem) => void }) {
  const href = item.kind === 'chapter' ? routeHref({ name: 'sources', open: item.series }) : routeHref({ name: 'live' })
  // A site the app reads in place opens the chapter itself; others open the series.
  const readHref = item.kind === 'chapter' && canReadInApp(item.series.source)
    ? sourceReadHref(item.series.source, item.series.series_id, item.firstChapterId)
    : href
  const place = item.kind === 'chapter' ? placeOf(item.series) : null
  return (
    <li className="updates-row" data-testid={`update-${item.key}`}>
      {item.kind === 'chapter' && <SearchCover entry={{ source: item.series.source, series_id: item.series.series_id, cover_url: '' }} />}
      <span className="updates-main">
        <span className="updates-head">
          <a className="updates-title" href={href}>{item.title}</a>
          {item.kind === 'chapter' && (
            <Badge tone="accent">+{item.count} new</Badge>
          )}
        </span>
        <span className="muted updates-sub">
          {item.kind === 'chapter' ? `${item.sourceName}${place ? ` · ${place.label}` : ''}` : `${item.detail}${item.state === 'upcoming' ? startsText(item.startsAt) : ''}`}
          {' · '}
          <time dateTime={isoTime(item.at)}>{ago(item.at)}</time>
        </span>
      </span>
      {item.kind === 'live' ? (
        <>
          <Badge tone={item.state === 'live' ? 'accent' : 'info'}>{item.state === 'live' ? 'Live' : 'Scheduled'}</Badge>
          <ButtonLink variant="secondary" size="sm" href={href}>Open</ButtonLink>
        </>
      ) : (
        <span className="updates-actions">
          <ButtonLink variant="secondary" size="sm" href={readHref} onClick={() => saveReadInfo(browserStorage(), item.series.source, item.series.series_id, { title: item.series.title, site: item.sourceName })}>Read</ButtonLink>
          <button type="button" className={buttonClass('ghost', 'sm')} aria-label={`Dismiss ${item.title}`} title="Dismiss" disabled={busy} onClick={() => onDismiss(item)}>×</button>
        </span>
      )}
    </li>
  )
}

/** A tracked series with nothing new: where this browser stopped, and Resume there (or Open the series). */
function UpToDate({ row }: { row: UpToDateRow }) {
  const { source, series_id } = row.series
  const href = routeHref({ name: 'sources', open: { source, series_id, title: row.title } })
  const place = placeOf(row.series)
  const resume = place && canReadInApp(source) ? sourceReadHref(source, series_id, place.chapter, place.page) : null
  return (
    <li className="updates-row" data-testid={`uptodate-${row.key}`}>
      <SearchCover entry={{ source, series_id, cover_url: '' }} />
      <span className="updates-main">
        <a className="updates-title" href={href}>{row.title}</a>
        <span className="muted updates-sub">{row.sourceName} · {place ? place.label : 'Not started'}</span>
      </span>
      <span className="updates-actions">
        {resume ? (
          <ButtonLink variant="secondary" size="sm" href={resume} onClick={() => saveReadInfo(browserStorage(), source, series_id, { title: row.title, site: row.sourceName })}>Resume</ButtonLink>
        ) : (
          <ButtonLink variant="secondary" size="sm" href={href}>Open</ButtonLink>
        )}
      </span>
    </li>
  )
}

export default function UpdatesPage() {
  const features = useFeatures()
  const sourcesOn = featureOn('sources', features)
  const remote = usePcOnly() === 'remote'
  const session = useSession()
  const canAct = sourcesOn && (!remote || canImportSources(session))
  const [data, setData] = useState<Loaded | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [filter, setFilter] = useState<UpdateFilter>('all')
  const canFollow = useHolds('media.import_url')
  const [dismissBusy, setDismissBusy] = useState(false)
  const [dismissError, setDismissError] = useState<unknown>(null)
  const [undo, setUndo] = useState<{ title: string; ids: number[] } | null>(null)
  const check = useSourcesJob<CheckResult>(canAct ? CHECK_JOB_ID : null)

  const loads = useRef(latestOnly())
  const load = useCallback(() => {
    const isLatest = loads.current.start()
    // One failing list must not hide the other: chapters and channels come from different stores.
    let failure: unknown = null
    const keep = <T,>(fallback: T) => (e: unknown) => {
      failure ??= e
      return fallback
    }
    return Promise.all([
      sourcesOn ? listNotifications().catch(keep([] as SourceNotification[])) : [],
      sourcesOn ? listTracked().catch(keep([] as TrackedSeries[])) : [],
      sourcesOn ? listSources().catch(keep([] as SourceSummary[])) : [],
      listFollows().then((r) => r.items, keep([] as LiveFollow[])),
    ]).then(([notifications, tracked, sources, follows]) => {
      if (!isLatest()) return
      setData({ notifications, tracked, sources, follows })
      setError(failure)
    })
  }, [sourcesOn])

  useEffect(() => {
    void load()
  }, [load])

  // The list reloads by itself when a check this page started ends.
  const reloaded = useRef<CheckResult | null>(null)
  useEffect(() => {
    if (check.status === 'done' && check.startedHere && check.result && reloaded.current !== check.result) {
      reloaded.current = check.result
      void load()
    }
  }, [check.status, check.startedHere, check.result, load])

  const display = (name: string) => data?.sources.find((s) => s.name === name)?.display_name ?? name
  const sourceKind = (name: string) => {
    const s = data?.sources.find((x) => x.name === name)
    return s ? kindOf(s) : 'comics'
  }
  const all = data ? buildUpdates(data.notifications, data.tracked, data.follows, display, sourceKind) : []
  const items = filterUpdates(all, filter)
  // Without the new-chapter list every tracked series would look up to date, so the group waits for a good load.
  const quiet = data && !error ? upToDateRows(data.tracked, all, display, sourceKind) : []
  const shownQuiet = filterUpdates(quiet, filter)

  async function dismiss(item: UpdateItem) {
    if (item.kind !== 'chapter') return
    setDismissError(null)
    setDismissBusy(true)
    try {
      await Promise.all(item.ids.map((id) => dismissNotification(id)))
      setData((d) => d && { ...d, notifications: d.notifications.filter((n) => !item.ids.includes(n.id)) })
      setUndo({ title: item.series.title, ids: item.ids })
    } catch (e) {
      setDismissError(e)
      void load()
    } finally {
      setDismissBusy(false)
    }
  }

  async function restore(ids: number[]) {
    setDismissError(null)
    setDismissBusy(true)
    try {
      const back = await Promise.all(ids.map((id) => restoreNotification(id)))
      setData((d) => d && { ...d, notifications: [...d.notifications, ...back.filter((b) => !d.notifications.some((n) => n.id === b.id))].sort((a, b) => b.id - a.id) })
      setUndo(null)
    } catch (e) {
      setDismissError(e)
    } finally {
      setDismissBusy(false)
    }
  }

  const running = check.status === 'running'
  const result = check.status === 'done' ? check.result : null
  const failures = result ? Object.entries(result.errors) : []
  const tracked = data?.tracked ?? []

  return (
    <PageShell
      width="wide"
      title="Updates"
      label="Updates"
      meta={sourcesOn
        ? <p className="page-meta"><a className="touch-link" href={routeHref({ name: 'following' })}>{data && !error ? `${tracked.length} tracked series` : PAGE_NAMES.tracked}</a>{data && !error && withNewText(all)}</p>
        : 'New chapters and channels that are live or scheduled, newest first.'}
      back={sourcesOn ? <OnlineSegment current="updates" /> : undefined}
      actions={canAct && tracked.length > 0 ? (
        <button type="button" className={buttonClass('primary')} disabled={running} onClick={() => check.start(() => startCheckNow())}>
          {running ? 'Checking…' : 'Check now'}
        </button>
      ) : undefined}
    >
      {(running || result || check.startError || check.error) && (
        <div className="sources-check" data-testid="sources-check">
          <p className="muted" aria-live="polite">
            {running ? `${check.message ?? 'Checking tracked series…'} ${sourceProgressPercent(check.progress)}`.trim() : result ? checkSummary(result) : ''}
          </p>
          {failures.length > 0 && (
            <details>
              <summary>Why {failures.length === 1 ? 'one' : `${failures.length}`} failed</summary>
              <ul>{failures.map(([title, why]) => <li key={title}>{title}: {why}</li>)}</ul>
            </details>
          )}
          <ErrorBanner error={check.startError ?? check.error} onDismiss={check.startError ? check.clearStartError : check.reset} describe={{ serverText: true }} />
        </div>
      )}
      <RetryBanner error={error} what="updates" onRetry={() => void load()} />
      <ErrorBanner error={dismissError} onDismiss={() => setDismissError(null)} />
      <div className="updates-filters" role="group" aria-label="Show">
        {UPDATE_FILTERS.map((f) => (
          <button key={f.id} type="button" className={buttonClass(filter === f.id ? 'primary' : 'secondary', 'sm')} aria-pressed={filter === f.id} onClick={() => setFilter(f.id)}>{f.label}</button>
        ))}
      </div>
      <p className="muted" role="status" data-testid="new-chapters-undo" hidden={!undo}>
        {undo && (
          <>
            Dismissed {undo.title}.{' '}
            <button type="button" className="link" data-undo-notice disabled={dismissBusy} onClick={() => void restore(undo.ids)}>Undo</button>
          </>
        )}
      </p>
      {data && !error && items.length + shownQuiet.length === 0 && (all.length + quiet.length > 0 ? (
        <EmptyState variant="filtered" testId="updates-empty" onClear={() => setFilter('all')}>Nothing of that kind in the list.</EmptyState>
      ) : (
        <EmptyState variant="first-run" testId="updates-empty" action={sourcesOn
          ? <ButtonLink href={sourcesHref()}>Browse for a series</ButtonLink>
          : canFollow && <ButtonLink href={routeHref({ name: 'live' })}>Follow a channel</ButtonLink>}>
          Nothing new yet: chapters of tracked series show up here after a check, and followed channels after Check now on the Live page (or every hour, if you turned that on).
        </EmptyState>
      ))}
      {data && !error && items.length === 0 && shownQuiet.length > 0 && (
        <p className="muted" data-testid="updates-nothing-new">Nothing new yet: new chapters of tracked series show up here after a check.</p>
      )}
      {items.length > 0 && (
        <Paged items={items} testId="updates-more">
          {(visible) => groupByDay(visible).map((g) => (
            <section key={g.heading} className="updates-day" aria-label={g.heading}>
              <h2 className="updates-day-title">{g.heading}</h2>
              <ul className="updates-list">{g.items.map((i) => <Row key={i.key} item={i} busy={dismissBusy} onDismiss={dismiss} />)}</ul>
            </section>
          ))}
        </Paged>
      )}
      {shownQuiet.length > 0 && (
        <section className="updates-day" aria-label="Up to date">
          <h2 className="updates-day-title">Up to date</h2>
          <Paged items={shownQuiet} testId="uptodate-more">
            {(visible) => <ul className="updates-list">{visible.map((r) => <UpToDate key={r.key} row={r} />)}</ul>}
          </Paged>
        </section>
      )}
      {!data && <p className="muted" role="status">Loading…</p>}
      {sourcesOn && canAct && (
        <Section title="Update settings" storageKey="updates.settings" summary="Check interval, Download new chapters">
          <AutoImportLine />
        </Section>
      )}
    </PageShell>
  )
}
