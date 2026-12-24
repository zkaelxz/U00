import { useState } from 'react'

import { setDramaSeries } from '../../../api/library'
import { listAllSeries, type SeriesListItem } from '../../../api/series'
import { ErrorBanner } from '../../../components/ErrorBanner'
import { Field } from '../../../components/Field'
import { ShareConfirm } from '../../../components/ShareConfirm'
import { buttonClass } from '../../../components/uiClasses'
import { routeHref } from '../../../router'
import { needsShareConfirm, NEW_SERIES, newSeriesProblem, seriesUpdate } from '../detailsForm'
import { useStage } from '../StageContext'
import { stageLabel } from '../stages'
import { titleKind } from '../titleKind'
import './seriesAssign.css'
import { useCancellableEffect } from '../../../hooks/useCancellableEffect'

// The series picker inside the glossary box, and in place of a comic's cast
// until it has a series. Glossary terms and the cast belong to a series, so a
// drama with none gets a one-tap "Create series" (named after the drama) plus
// the same picker Edit details uses; both write through POST
// /api/dramas/{id}/series.
export function SeriesAssign({ holds = 'terms' }: { holds?: 'terms' | 'cast' }) {
  const { dramaId, drama, refetchDrama } = useStage()
  const current = drama.series_id == null ? '' : String(drama.series_id)
  const [series, setSeries] = useState<SeriesListItem[] | null>(null)
  const [choice, setChoice] = useState(current)
  const [newName, setNewName] = useState('')
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)
  const [error, setError] = useState<unknown>(null)
  // The choice waiting for the go-ahead to share a private title.
  const [askShare, setAskShare] = useState<[choice: string, newName: string] | null>(null)
  const [reloads, setReloads] = useState(0)

  // Follow the drama when its series changes elsewhere (Edit details).
  const [seenCurrent, setSeenCurrent] = useState(current)
  if (seenCurrent !== current) {
    setSeenCurrent(current)
    setChoice(current)
    setAskShare(null)
  }

  useCancellableEffect((cancelled) => {
    listAllSeries().then(
      (r) => !cancelled() && setSeries(r.items),
      () => !cancelled() && setSeries([]), // the picker still offers "+ New series…"
    )
  }, [reloads])

  const title = (drama.title_en || drama.title_zh || '').trim()
  const name = series?.find((s) => String(s.id) === current)?.name ?? (current ? `Series #${current}` : '')

  const save = (c: string, n: string, confirmShare = false) => {
    const bad = newSeriesProblem(c, n)
    setProblem(bad)
    if (bad) return
    setBusy(true)
    setAskShare(null)
    setDramaSeries(dramaId, { ...seriesUpdate(c, n), ...(confirmShare && { confirm_share: true }) }).then(
      () => {
        setBusy(false)
        setError(null)
        setNewName('')
        if (c === NEW_SERIES) setReloads((x) => x + 1)
        refetchDrama()
      },
      (e: unknown) => {
        setBusy(false)
        const asks = needsShareConfirm(e)
        setAskShare(asks ? [c, n] : null)
        setError(asks ? null : e)
      },
    )
  }

  const options = series ?? []
  const listed = current === '' || options.some((s) => String(s.id) === current)
  const dirty = choice !== current
  const reason = !dirty ? null : choice === NEW_SERIES && !newName.trim() ? 'Still needed: a name for the new series.' : null

  return (
    <div className="series-assign" data-testid="series-assign">
      {current === '' ? (
        <div className="series-assign-empty" role="note">
          <p>
            <strong>This title isn't in a series.</strong>{' '}
            {holds === 'cast'
              ? 'A cast belongs to a series and is shared by every title in it, so this title needs a series first.'
              : 'Terms belong to a series and are shared by every title in it. Saving the first term gives this title a series of its own.'}
          </p>
          {title && (
            <button type="button" className={buttonClass('primary', 'sm')} disabled={busy} onClick={() => save(NEW_SERIES, title)}>
              Create series “{title}”
            </button>
          )}
        </div>
      ) : (
        <p className="muted" data-testid="series-assign-current">
          Terms are shared by every title in <strong>{name}</strong>.{' '}
          <a href={routeHref({ name: 'series', id: Number(current) })}>Open series page</a>
        </p>
      )}
      <div className="series-assign-row">
        <Field label="Series" help={`Changing it here is the same as Series in Edit details (${stageLabel('source', titleKind(drama.media_type, drama.content_mode))} stage).`}>
          <select value={choice} disabled={busy} onChange={(e) => { setProblem(null); setAskShare(null); setChoice(e.target.value) }}>
            <option value="">No series</option>
            {!listed && <option value={current}>{name}</option>}
            {options.map((s) => <option key={s.id} value={String(s.id)}>{s.name}</option>)}
            <option value={NEW_SERIES}>+ New series…</option>
          </select>
        </Field>
        {choice === NEW_SERIES && (
          <Field label="New series name" error={problem ?? undefined}>
            <input value={newName} maxLength={300} placeholder={title} onChange={(e) => { setProblem(null); setAskShare(null); setNewName(e.target.value) }} />
          </Field>
        )}
      </div>
      {dirty && (
        <div className="actions">
          <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy || !!reason} onClick={() => save(choice, newName)}>
            {choice === NEW_SERIES ? 'Create and assign' : choice === '' ? 'Remove from series' : 'Move to this series'}
          </button>
          {reason && <span className="muted">{reason}</span>}
        </div>
      )}
      {askShare && <ShareConfirm busy={busy} onConfirm={() => save(...askShare, true)} onCancel={() => setAskShare(null)} />}
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
    </div>
  )
}
