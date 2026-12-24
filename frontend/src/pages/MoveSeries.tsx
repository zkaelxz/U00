/*
 * Move to another site (#/move-series?source=…&series=…): find a tracked series on the other sites, pick a match, see
 * which chapters match, move, undo. With kind=saved the series is a folder of saved chapters, and the move decides where
 * its next chapters come from. One page: a picked match takes the place of the list until "‹ Other matches".
 */
import { useState } from 'react'

import { listMigrations, listSources, listTracked } from '../api/sources'
import { ButtonLink } from '../components/Button'
import { EmptyState } from '../components/EmptyState'
import { PageShell } from '../components/PageShell'
import { RetryBanner } from '../components/RetryBanner'
import { useLoad } from '../hooks/useLoad'
import { usePcOnly } from '../hooks/usePcOnly'
import { canImportSources, useSession } from '../hooks/useSession'
import { Breadcrumbs } from '../nav/BreadcrumbNav'
import { routeCrumbs } from '../nav/breadcrumbs'
import { PAGE_NAMES } from '../nav/navItems'
import { routeHref } from '../router'
import type { MigrateCandidate, MovingSeries, TrackedSeries } from '../types/sources'
import { seriesTitle } from './manga/mangaLogic'
import { CompareMatch } from './moveSeries/CompareMatch'
import { FindMatches } from './moveSeries/FindMatches'
import { focusOnShow, leftBy, sameSeries, siteTrouble, type SeriesKey } from './moveSeries/moveModel'
import { Moved } from './moveSeries/UndoMove'
import { openerKey } from './sources/sourcesFormat'
import './sources/sources.css'
import './moveSeries/moveSeries.css'

type Done = { id: number; to: SeriesKey; title: string; just: boolean }

export default function MoveSeriesPage({ moving }: { moving: MovingSeries }) {
  const saved = moving.kind === 'saved'
  const remote = usePcOnly() === 'remote'
  const session = useSession()
  const mayImport = !remote || canImportSources(session)
  const [reloadKey, setReloadKey] = useState(0)
  const reload = () => setReloadKey((k) => k + 1)
  const tracked = useLoad(listTracked, reloadKey)
  const sources = useLoad(listSources, reloadKey)
  const moves = useLoad(listMigrations, reloadKey)
  const [pick, setPick] = useState<MigrateCandidate | null>(null)
  const [moved, setMoved] = useState<Done | null>(null)
  // After an undo: the tracked list it answered with, and the move that is gone.
  const [undone, setUndone] = useState<{ id: number; tracked: TrackedSeries[] } | null>(null)

  const display = (name: string) => sources.data?.find((s) => s.name === name)?.display_name ?? name
  const row = (undone?.tracked ?? tracked.data)?.find((t) => sameSeries(t, moving))
  // Tracked here again since the move: there is a series to move, and the row of the other site keeps its Undo.
  const earlier = row ? undefined : leftBy((moves.data ?? []).filter((m) => m.id !== undone?.id), moving)
  const done: Done | null = moved ?? (earlier ? { id: earlier.id, to: { source: earlier.new_source, series_id: earlier.new_series_id }, title: earlier.title, just: false } : null)
  const own = saved ? seriesTitle(moving.series_id) : row && row.title !== row.series_id ? row.title : ''
  const name = own || done?.title || moving.series_id
  const site = saved ? moving.source : display(moving.source)
  const error = tracked.error ?? sources.error ?? moves.error
  const loading = !tracked.data || !sources.data || !moves.data
  const trouble = row && !done && siteTrouble(row, site)

  function back() {
    const key = pick && openerKey(pick.source, pick.series_id)
    setPick(null)
    // Once the list shows again: focus on the match it was left from.
    if (key) requestAnimationFrame(() => document.querySelector<HTMLElement>(`[data-pick="${CSS.escape(key)}"]`)?.focus())
  }

  return (
    <PageShell
      width="standard"
      className="move-page"
      title={saved ? 'Continue from another site' : 'Move to another site'}
      meta={`${name} · ${site}`}
      headExtra={trouble && <p className="warn">{trouble}</p>}
      back={<Breadcrumbs crumbs={routeCrumbs({ name: 'move-series', kind: moving.kind, source: moving.source, series_id: moving.series_id }, { title: name })} />}
    >
      {!mayImport ? (
        <EmptyState variant="blocked" testId="move-blocked">Moving a series needs the Sources import right. Ask the admin to turn it on for you.</EmptyState>
      ) : loading ? (
        error ? <RetryBanner error={error} what="this series" onRetry={reload} /> : <p className="muted" role="status">Loading…</p>
      ) : (
        <>
          {undone && !moved && <p role="status" tabIndex={-1} ref={focusOnShow}>The move was undone.</p>}
          {done && (
            <Moved
              kind={moving.kind} site={display(done.to.source)} id={done.id} to={done.to} name={done.title || name} just={done.just}
              onUndone={(list) => { setMoved(null); setUndone({ id: done.id, tracked: list }); reload() }}
            />
          )}
          {!saved && !row && !done && (
            <EmptyState variant="blocked" testId="move-not-tracked" action={<ButtonLink href={routeHref({ name: 'following' })}>{PAGE_NAMES.tracked}</ButtonLink>}>
              This series isn't tracked any more, so there is nothing to move.
            </EmptyState>
          )}
          {(saved || (row && !done)) && (
            <FindMatches moving={moving} own={own} display={display} remote={remote} hidden={pick !== null} onPick={setPick} />
          )}
          {pick && (
            <CompareMatch
              key={openerKey(pick.source, pick.series_id)}
              from={moving} name={name} oldSite={site} pick={pick} site={display(pick.source)} remote={remote} onBack={back}
              onMoved={(answer) => {
                setPick(null)
                setMoved({ id: answer.migration_id, to: { source: pick.source, series_id: pick.series_id }, title: name, just: true })
                reload()
              }}
            />
          )}
        </>
      )}
    </PageShell>
  )
}
