/** The Options sheet of one tracked series: its last check, where its new chapters go, moving it to another site, and Untrack. */
import { setTrackedDrama, setTrackedSave, untrackSeries } from '../../api/sources'
import { ButtonLink } from '../../components/Button'
import { ConfirmButton } from '../../components/ConfirmButton'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { Sheet } from '../../components/Sheet'
import { Toggle } from '../../components/Toggle'
import { useAction } from '../../hooks/useAction'
import { pluralLocale } from '../../labels'
import { workspaceHref } from '../../components/libraryView'
import { routeHref } from '../../router'
import type { SourceMigration, SourceSummary, TrackedSeries } from '../../types/sources'
import { cameBy, siteTrouble } from '../moveSeries/moveModel'
import { UndoMove } from '../moveSeries/UndoMove'
import { trackedDramaChoices } from '../sources/sourcesSettings'
import { dramaLabel } from '../sources/urlImportFormat'
import { useDramaList } from '../sources/useDramaList'
import { checkLine, type FollowingRow } from './followingModel'

type Props = {
  // null while the list of sites is unknown, `sitesFailed` when it could not be read.
  sources: SourceSummary[] | null
  sitesFailed: boolean
  // The moves made so far: a series that came by one can be put back.
  moves: SourceMigration[]
  // False on another device for a member without the Sources import right.
  canAct: boolean
  onTracked: (list: TrackedSeries[]) => void
  onUntracked: (row: FollowingRow, list: TrackedSeries[]) => void
  onUndone: (move: SourceMigration, list: TrackedSeries[]) => void
}

export function FollowOptionsSheet({ row, onClose, ...rest }: Props & { row: FollowingRow | null; onClose: () => void }) {
  return (
    <Sheet open={row !== null} title={row?.title ?? ''} onClose={onClose}>
      {row && <FollowOptions key={row.key} row={row} {...rest} />}
    </Sheet>
  )
}

export function FollowOptions({ row, sources, sitesFailed, moves, canAct, onTracked, onUntracked, onUndone }: Props & { row: FollowingRow }) {
  const t = row.series
  const source = sources?.find((s) => s.name === t.source)
  const trouble = siteTrouble(t, source?.display_name ?? t.source)
  const move = cameBy(moves, t)
  const failing = t.failing_saves?.length ?? 0
  const change = useAction(async (send: () => Promise<TrackedSeries[]>) => onTracked(await send()))
  const untrack = useAction(async () => onUntracked(row, await untrackSeries(t.source, t.series_id)))
  return (
    <>
      <p className={`following-note ${t.last_check_error && !t.extension_only ? 'warn' : 'muted'}`}>{checkLine(t)}</p>
      {trouble && <p className="following-note warn">{trouble}{canAct && ' Move this series to another site.'}</p>}
      {failing > 0 && (
        <p className="following-note warn">
          {pluralLocale(failing, 'chapter')} {failing === 1 ? 'keeps' : 'keep'} failing to save as CBZ.{' '}
          <a href={routeHref({ name: 'sources', open: { source: t.source, series_id: t.series_id, title: row.title } })}>Open the series</a> to try again.
        </p>
      )}
      <ErrorBanner error={change.error ?? untrack.error} onDismiss={change.error ? change.clearError : untrack.clearError} describe={{ serverText: true, conflictAsTitle: true }} />
      {canAct && (source || sources === null) && (
        <ImportInto series={t} source={source} sitesFailed={sitesFailed} busy={change.busy} onPick={(id) => void change.run(() => setTrackedDrama(t.source, t.series_id, id))} />
      )}
      {canAct && source?.supports.get_pages && (
        <div className="toggle-list">
          <Field label="Save new chapters as CBZ">
            <Toggle checked={t.save_cbz} disabled={change.busy} onChange={(on) => void change.run(() => setTrackedSave(t.source, t.series_id, on))} />
          </Field>
        </div>
      )}
      {!canAct && <p className="following-note muted">Changing this needs the Sources import right.</p>}
      <div className="actions">
        {t.drama_id != null && <ButtonLink href={workspaceHref(t.drama_id)}>Open title</ButtonLink>}
        {canAct && (
          <>
            <ButtonLink href={routeHref({ name: 'move-series', kind: 'tracked', source: t.source, series_id: t.series_id })} aria-label={`Move ${row.title}`}>Move…</ButtonLink>
            {move && <UndoMove id={move.id} to={t} name={row.title} onUndone={(list) => onUndone(move, list)} />}
            <ConfirmButton label="Untrack…" verb="untrack" name={row.title} busy={untrack.busy} onConfirm={() => void untrack.run()} />
          </>
        )}
      </div>
    </>
  )
}

function ImportInto({ series, source, sitesFailed, busy, onPick }: { series: TrackedSeries; source: SourceSummary | undefined; sitesFailed: boolean; busy: boolean; onPick: (id: number | null) => void }) {
  const titles = useDramaList()
  const choices = trackedDramaChoices(titles.items ?? [], source)
  const linked = series.drama_id != null && !choices.some((d) => d.id === series.drama_id) ? series.drama_id : null
  const linkedTitle = titles.items?.find((d) => d.id === linked)
  const failed = (titles.items === null && !!titles.error) || sitesFailed
  return (
    <Field label="Auto-import into" help="Where new chapters go when auto-import is on." error={failed ? "Couldn't load your titles." : null}>
      <select value={series.drama_id ?? ''} disabled={busy || !source || !titles.items} onChange={(e) => onPick(e.target.value ? Number(e.target.value) : null)}>
        <option value="">None</option>
        {linked !== null && <option value={linked}>{linkedTitle ? dramaLabel(linkedTitle) : `Title #${linked}`}</option>}
        {choices.map((d) => <option key={d.id} value={d.id}>{dramaLabel(d)}</option>)}
      </select>
    </Field>
  )
}
