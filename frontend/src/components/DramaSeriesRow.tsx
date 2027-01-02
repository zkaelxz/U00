import { useState } from 'react'

import { setDramaSeries } from '../api/library'
import { listAllSeries, type SeriesListItem } from '../api/series'
import type { DramaDetail } from '../api/types'
import { useCancellableEffect } from '../hooks/useCancellableEffect'
import { useHolds } from '../hooks/useHolds'
import { routeHref } from '../router'
import { needsShareConfirm, NEW_SERIES, newSeriesProblem, seriesUpdate } from '../pages/workspace/detailsForm'
import { ErrorBanner } from './ErrorBanner'
import { ShareConfirm } from './ShareConfirm'
import { buttonClass } from './uiClasses'

interface Props {
  drama: DramaDetail
  onChanged: (drama: DramaDetail) => void
}

// Which series a title is in, and the way to file it. A title in no series
// has no glossary, so the popup says so plainly. Writes go through the
// series-only route (library.create), so it works from away too.
export function DramaSeriesRow({ drama, onChanged }: Props) {
  const canEdit = useHolds('library.create')
  const [series, setSeries] = useState<SeriesListItem[] | null>(null)
  const [editing, setEditing] = useState(false)
  const [choice, setChoice] = useState('')
  const [newName, setNewName] = useState('')
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [askShare, setAskShare] = useState(false)
  const [reloads, setReloads] = useState(0)
  const [fixedNames, setFixedNames] = useState(0)

  useCancellableEffect((cancelled) => {
    listAllSeries().then(
      (r) => !cancelled() && setSeries(r.items),
      () => !cancelled() && setSeries([]), // the picker still offers "+ New series…"
    )
  }, [reloads])

  // A series the app made only to hold this title's own terms is shown as no series; the terms stay on the title.
  const current = drama.series_id == null || drama.series_glossary_only ? '' : String(drama.series_id)
  const name = series?.find((s) => String(s.id) === current)?.name ?? (current ? `Series #${current}` : '')
  const options = series ?? []
  const dirty = choice !== current
  const needsName = choice === NEW_SERIES && !newName.trim()

  const startEditing = () => {
    setChoice(current)
    setNewName('')
    setProblem(null)
    setError(null)
    setAskShare(false)
    setFixedNames(0)
    setEditing(true)
  }

  const save = (confirmShare = false) => {
    const bad = newSeriesProblem(choice, newName)
    setProblem(bad)
    if (bad) return
    setBusy(true)
    setAskShare(false)
    setDramaSeries(drama.id, { ...seriesUpdate(choice, newName), ...(confirmShare && { confirm_share: true }) }).then(
      (d) => {
        setBusy(false)
        setEditing(false)
        setFixedNames(d.names_fixed ?? 0)
        if (choice === NEW_SERIES) setReloads((x) => x + 1)
        onChanged(d)
      },
      (e: unknown) => {
        setBusy(false)
        const asks = needsShareConfirm(e)
        setAskShare(asks)
        setError(asks ? null : e)
      },
    )
  }

  return (
    <div className="drama-series" data-testid="drama-series">
      <div className="drama-series-line">
        <span className="drama-series-label">Series</span>
        {current === '' ? (
          <span>No series <span className="muted">
            {drama.series_glossary_only ? '(its own names and terms stay with this title)' : '(no shared glossary)'}
          </span></span>
        ) : (
          <a href={routeHref({ name: 'series', id: Number(current) })}>{name}</a>
        )}
        {canEdit && !editing && (
          <button type="button" className={buttonClass('ghost', 'sm')} onClick={startEditing}>
            {current === '' ? 'Add to series…' : 'Change…'}
          </button>
        )}
      </div>
      {fixedNames > 0 && !editing && (
        <p className="muted" role="status">
          {fixedNames === 1 ? '1 name' : `${fixedNames} names`} fixed in the lines to match the series glossary. Undo it from History.
        </p>
      )}
      {editing && (
        <div className="drama-series-edit">
          <select aria-label="Series" value={choice} disabled={busy}
            onChange={(e) => { setProblem(null); setAskShare(false); setChoice(e.target.value) }}>
            <option value="">No series</option>
            {current !== '' && !options.some((s) => String(s.id) === current) && <option value={current}>{name}</option>}
            {options.map((s) => <option key={s.id} value={String(s.id)}>{s.name}</option>)}
            <option value={NEW_SERIES}>+ New series…</option>
          </select>
          {choice === NEW_SERIES && (
            <input aria-label="New series name" value={newName} maxLength={300} disabled={busy}
              placeholder={(drama.title_en || drama.title_zh || '').trim()}
              onChange={(e) => { setProblem(null); setAskShare(false); setNewName(e.target.value) }} />
          )}
          {problem && <p className="error" role="alert">{problem}</p>}
          {askShare ? (
            <ShareConfirm busy={busy} onConfirm={() => save(true)} onCancel={() => setAskShare(false)} />
          ) : (
            <div className="actions">
              <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy || !dirty || needsName} onClick={() => save()}>
                {choice === NEW_SERIES ? 'Create and add' : choice === '' ? 'Remove from series' : 'Save'}
              </button>
              <button type="button" className={buttonClass('ghost', 'sm')} disabled={busy} onClick={() => setEditing(false)}>Cancel</button>
            </div>
          )}
          <ErrorBanner error={error} onDismiss={() => setError(null)} />
        </div>
      )}
    </div>
  )
}
