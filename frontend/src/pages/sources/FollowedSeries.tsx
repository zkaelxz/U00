import { useState } from 'react'

import { Paged } from '../../components/ShowMore'
import { setTrackedDrama, setTrackedSave } from '../../api/sources'
import { ButtonLink } from '../../components/Button'
import { ConfirmButton } from '../../components/ConfirmButton'
import { ErrorBanner } from '../../components/ErrorBanner'
import { pluralLocale } from '../../labels'
import { routeHref } from '../../router'
import type { SourceMigration, SourceSummary, TrackedSeries } from '../../types/sources'
import { cameBy, siteTrouble } from '../moveSeries/moveModel'
import { UndoMove } from '../moveSeries/UndoMove'
import { ago, isoTime, until } from './sourcesFormat'
import { trackedDramaChoices } from './sourcesSettings'
import { dramaLabel } from './urlImportFormat'
import { useDramaList } from './useDramaList'

type Props = {
  tracked: TrackedSeries[]
  // The moves made so far: a series that came by one can be put back.
  moves: SourceMigration[]
  sources: SourceSummary[] | null
  display: (source: string) => string
  // False from another device while Sources writes are PC only: no drama link, no move.
  canAct: boolean
  onUntrack: (t: TrackedSeries) => void
  onTracked: (t: TrackedSeries[]) => void
  onUndone: () => void
  untrackBusy: string | null
  untrackError: unknown
  clearUntrackError: () => void
}

const AUTO_HELP =
  'Auto-import into: where a series’ new chapters go when auto-import is on. Otherwise they are only listed here.'

/** The tracked series: where each one's new chapters go, saving as CBZ, moving to another site, and Untrack. */
export function FollowedSeries({
  tracked, moves, sources, display, canAct, onUntrack, onTracked, onUndone, untrackBusy, untrackError, clearUntrackError,
}: Props) {
  const [error, setError] = useState<unknown>(null)
  const [linking, setLinking] = useState<string | null>(null)
  const dramas = useDramaList(canAct && tracked.length > 0)

  async function saveCbz(t: TrackedSeries, on: boolean) {
    const key = `${t.source}:${t.series_id}`
    setError(null)
    setLinking(key)
    try {
      onTracked(await setTrackedSave(t.source, t.series_id, on))
    } catch (e) {
      setError(e)
    } finally {
      setLinking(null)
    }
  }

  async function link(t: TrackedSeries, value: string) {
    const key = `${t.source}:${t.series_id}`
    setError(null)
    setLinking(key)
    try {
      onTracked(await setTrackedDrama(t.source, t.series_id, value ? Number(value) : null))
    } catch (e) {
      setError(e)
    } finally {
      setLinking(null)
    }
  }

  return (
    <>
      <ErrorBanner error={error ?? untrackError} onDismiss={() => (error ? setError(null) : clearUntrackError())} />
      <ErrorBanner error={dramas.error} />
      {tracked.length > 0 && (
        <>
          {canAct && <p className="muted sources-auto-help">{AUTO_HELP}</p>}
          <Paged items={tracked} testId="tracked-more">
            {(visible) => (
          <ul className="sources-rows sources-tracked">
            {visible.map((t) => {
              const key = `${t.source}:${t.series_id}`
              const source = sources?.find((s) => s.name === t.source)
              const choices = trackedDramaChoices(dramas.items ?? [], source)
              const current = t.drama_id !== null && !choices.some((d) => d.id === t.drama_id)
              const name = t.title || t.series_id
              const trouble = siteTrouble(t, display(t.source))
              const made = canAct ? cameBy(moves, t) : undefined
              const failing = t.failing_saves?.length ?? 0
              return (
                <li key={key}>
                  <div className="sources-tracked-title">
                    {name} · {display(t.source)}
                    {t.extension_only ? (
                      <span className="muted"> · extension only: skipped</span>
                    ) : t.last_check_error ? (
                      <span className="warn"> · last check failed: {t.last_check_error}</span>
                    ) : !t.last_checked ? (
                      ' · not checked yet'
                    ) : (
                      <>
                        {' '}· checked <time dateTime={isoTime(t.last_checked)}>{ago(t.last_checked)}</time>
                      </>
                    )}
                    {t.next_check_at ? (
                      <>
                        {' '}· next check <time dateTime={isoTime(t.next_check_at)}>{until(t.next_check_at)}</time>
                      </>
                    ) : null}
                    {trouble && <p className="warn">{trouble}{canAct && ' Move this series to another site.'}</p>}
                    {failing > 0 && (
                      <p className="warn">
                        {pluralLocale(failing, 'chapter')} {failing === 1 ? 'keeps' : 'keep'} failing to save as CBZ.{' '}
                        <a href={routeHref({ name: 'sources', open: { source: t.source, series_id: t.series_id, title: name } })}>Open the series</a> to try again.
                      </p>
                    )}
                  </div>
                  <div className="sources-tracked-controls">
                    {canAct && (
                      <label className="sources-autoimport">
                        <span>Auto-import into</span>
                        <select
                          value={t.drama_id ?? ''}
                          disabled={!dramas.items || linking === key}
                          onChange={(e) => link(t, e.target.value)}
                        >
                          <option value="">None</option>
                          {current && <option value={t.drama_id!}>Title #{t.drama_id}</option>}
                          {choices.map((d) => (
                            <option key={d.id} value={d.id}>
                              {dramaLabel(d)}
                            </option>
                          ))}
                        </select>
                      </label>
                    )}
                    {canAct && source?.supports.get_pages && (
                      <label className="sources-autoimport">
                        <input
                          type="checkbox"
                          checked={t.save_cbz}
                          disabled={linking === key}
                          onChange={(e) => saveCbz(t, e.target.checked)}
                        />
                        <span>Save new chapters as CBZ</span>
                      </label>
                    )}
                    {canAct && (
                      <ButtonLink href={routeHref({ name: 'move-series', kind: 'tracked', source: t.source, series_id: t.series_id })} aria-label={`Move ${name}`}>Move…</ButtonLink>
                    )}
                    {made && <UndoMove id={made.id} to={t} name={name} onUndone={onUndone} />}
                    <ConfirmButton
                      label="Untrack…"
                      verb="untrack"
                      name={name}
                      busy={untrackBusy === key}
                      onConfirm={() => onUntrack(t)}
                    />
                  </div>
                </li>
              )
            })}
          </ul>
            )}
          </Paged>
        </>
      )}
    </>
  )
}
