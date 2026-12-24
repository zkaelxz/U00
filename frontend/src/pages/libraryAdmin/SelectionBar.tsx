import { useEffect, useRef, useState, type ReactNode } from 'react'

import { ApiError } from '../../api/client'
import { addQueueBulk } from '../../api/queue'
import { listAllSeries, type SeriesListItem } from '../../api/series'
import { bulkDelete, bulkSetSeries, bulkSetStatus, bulkSetTag, bulkTranslate, startExport, type BulkSeries } from '../../api/libraryAdmin'
import type { DramaSummary } from '../../api/types'
import { ErrorBanner } from '../../components/ErrorBanner'
import { ShareConfirm } from '../../components/ShareConfirm'
import { TypedConfirm } from '../../components/TypedConfirm'
import { routeHref } from '../../router'
import { useCancellableEffect } from '../../hooks/useCancellableEffect'
import { buttonClass } from '../../components/uiClasses'
import { useHolds } from '../../hooks/useHolds'
import type { PcMode } from '../../hooks/usePcOnly'
import { statusLabel, tagLabel } from '../../labels'
import { NEW_SERIES } from '../workspace/detailsForm'
import {
  ADMIN_JOB_IDS, LIBRARY_LIST_TAGS, LIBRARY_STATUSES, type LibraryListTag, type LibraryStatus,
} from '../../types/libraryAdmin'
import { ADD_STEP_LABELS, QUEUE_REPLACES_LINES, type AddStep } from '../jobs/queueModel'
import { AdminJobLine } from './AdminJobLine'
import {
  EXPORT_NEEDS, ORIGINALS_HELP, ORIGINALS_LABEL, TRANSLATE_NEEDS, describeBulkResult, describeDeleteResult, describeNoKeySkips, describeQueueAdd, describeTranslateSkips,
  exportableIds, shareQuestion, titleOf, translatableIds,
} from './libraryAdmin'
import { useAdminJob, type AdminJob } from './useAdminJob'

type Props = {
  selected: DramaSummary[]
  // Every loaded drama (names for dramas already gone from the selection).
  items: DramaSummary[]
  pc: PcMode
  phone: boolean
  // The page-level export job (shared with the Backup tab).
  exporter: AdminJob
  onClear: () => void
  // Phone: leave select mode.
  onDone: () => void
  // Something changed server-side: reload the list.
  onChanged: () => void
  onDeleted: (ids: number[]) => void
  // The last bulk result line; the page keeps it after the bar unmounts.
  onResult: (text: string | null) => void
  // Phone: the page's result line, shown inside the bar while it is open.
  result?: string | null
}

const translateError = (e: unknown): string | null => {
  if (!(e instanceof ApiError)) return null
  if (e.status === 409) return 'A bulk translation is already running.'
  if (e.status === 403) return "Bulk translate uses paid engines, which this account can't use."
  return null
}

// The household proxy refuses /api/library/admin/* (deploy/caddy) except bulk translate.
const NO_EDIT_NOTE = 'Changing status and lists is for the library admin.'
// PC-only calls (delete, export): a 403 means "not at the main PC".
const PC_ONLY_ERR = { pcOnly: true, serverText: true } as const

/** The sticky bar shown while at least one drama is selected (desktop), or in select mode (phone). */
export function SelectionBar({
  selected, items, pc, phone, exporter, onClear, onDone, onChanged, onDeleted, onResult, result,
}: Props) {
  const [busy, setBusy] = useState(false)
  // admin.library calls (status, lists): default error copy.
  const [adminError, setAdminError] = useState<unknown>(null)
  // local_only calls (delete): PC-only copy.
  const [deleteError, setDeleteError] = useState<unknown>(null)
  const [deleting, setDeleting] = useState(false)
  const [skips, setSkips] = useState<string | null>(null)
  const [menuOpen, setMenuOpen] = useState(false)
  const [withOriginals, setWithOriginals] = useState(false)
  const [queueStep, setQueueStep] = useState<AddStep>('translate')
  const [queueTonight, setQueueTonight] = useState(false)
  const [queueMsg, setQueueMsg] = useState<string | null>(null)
  const [queueError, setQueueError] = useState<unknown>(null)
  const menuRef = useRef<HTMLDetailsElement>(null)
  const summaryRef = useRef<HTMLElement>(null)
  const translate = useAdminJob(ADMIN_JOB_IDS.translate)
  const [seriesList, setSeriesList] = useState<SeriesListItem[]>([])
  const [seriesChoice, setSeriesChoice] = useState('')
  const [newSeriesName, setNewSeriesName] = useState('')

  const ids = selected.map((d) => d.id)
  const toTranslate = translatableIds(selected)
  const toExport = exportableIds(selected)
  const local = pc !== 'remote'
  // The server refuses status and list changes without admin.library.
  const canEdit = useHolds('admin.library')
  const canTranslate = useHolds('jobs.start')
  const name = (id: number) => {
    const d = items.find((x) => x.id === id)
    return d ? titleOf(d) : `#${id}`
  }

  // Same permission the server asks of the bulk series route.
  useCancellableEffect((cancelled) => {
    if (!canEdit) return
    // A failed list leaves the picker with "+ New series…" and "No series" only.
    listAllSeries().then((r) => !cancelled() && setSeriesList(r.items), () => {})
  }, [canEdit])

  // A move applies the series' defaults to the titles; moving back does not undo them.
  const [pendingSeries, setPendingSeries] = useState<{ text: string, titles: number[], series: BulkSeries } | null>(null)
  const askSeries = (target: string, series: BulkSeries) => {
    setPendingSeries({
      text: target === ''
        ? `Take ${n} title${n === 1 ? '' : 's'} out of their series? Their glossaries stop being shared with it.`
        : `Move ${n} title${n === 1 ? '' : 's'} into ${target}? They take the series' defaults for settings left blank, and moving them out again does not undo that.`,
      titles: ids,
      series,
    })
  }
  const confirmSeries = () => {
    if (!pendingSeries) return
    const { titles, series } = pendingSeries
    run(() => bulkSetSeries(titles, series), (r) => {
      const unshared = r.results.filter((x) => x.error === 'confirm_share').map((x) => x.drama_id)
      if (unshared.length) setPendingSeries({ text: shareQuestion(unshared, name), titles: unshared, series: { ...series, confirm_share: true } })
      return describeBulkResult(r)
    })
    setPendingSeries(null)
    setSeriesChoice('')
    setNewSeriesName('')
  }

  const closeMenu = (refocus: boolean) => {
    // Close the element itself too: its toggle event (which sets menuOpen)
    // may not have run yet, and then setMenuOpen(false) changes nothing.
    if (menuRef.current) menuRef.current.open = false
    setMenuOpen(false)
    if (refocus) summaryRef.current?.focus()
  }

  // Phone menu: an outside tap closes it and returns focus to Actions.
  useEffect(() => {
    if (!menuOpen) return
    const onDown = (e: PointerEvent) => {
      if (!menuRef.current?.contains(e.target as Node)) {
        setMenuOpen(false)
        summaryRef.current?.focus()
      }
    }
    document.addEventListener('pointerdown', onDown)
    return () => document.removeEventListener('pointerdown', onDown)
  }, [menuOpen])

  const run = <T,>(call: () => Promise<T>, done: (r: T) => string) => {
    closeMenu(false)
    setBusy(true)
    setAdminError(null)
    onResult(null)
    call().then(
      (r) => {
        setBusy(false)
        onResult(done(r))
        onChanged()
      },
      (e: unknown) => {
        setBusy(false)
        setAdminError(e)
      },
    )
  }

  const addToQueue = () => {
    closeMenu(false)
    setBusy(true)
    setQueueMsg(null)
    setQueueError(null)
    addQueueBulk(ids, queueStep, queueTonight).then(
      (r) => {
        setBusy(false)
        setQueueMsg(describeQueueAdd(r, name))
      },
      (e: unknown) => {
        setBusy(false)
        setQueueError(e)
      },
    )
  }

  const startTranslate = () => {
    setSkips(null)
    void translate.start(() => bulkTranslate(toTranslate)).then((r) => {
      if (r) setSkips(describeTranslateSkips(r.skipped, name))
    })
  }

  const remove = () => {
    setBusy(true)
    setDeleteError(null)
    bulkDelete(ids).then(
      (r) => {
        setBusy(false)
        setDeleting(false)
        onResult(describeDeleteResult(r, name))
        onDeleted(r.results.filter((x) => x.ok).map((x) => x.drama_id))
        onChanged()
      },
      (e: unknown) => {
        setBusy(false)
        setDeleteError(e)
      },
    )
  }

  const n = selected.length
  const translateMsg = translateError(translate.startError)
  const noKeyNote = translate.done ? describeNoKeySkips(translate.job?.result, name) : null
  // Reasons sit under their buttons in the phone menu, in the bar's lines on desktop.
  const reason = (show: boolean, id: string, text: string): ReactNode =>
    show ? <p className="muted" id={id} title={text}>{text}</p> : null
  const translateReason = reason(canTranslate && !toTranslate.length && n > 0, 'translate-needs', TRANSLATE_NEEDS)
  const exportReason = reason(local && !toExport.length && n > 0, 'export-needs', EXPORT_NEEDS)
  const editReason = reason(!canEdit, 'no-edit-note', NO_EDIT_NOTE)

  const actions = (
    <div className="bar-actions">
      {canEdit && <div className="bar-cluster">
      <div className="bar-group">
        <select
          aria-label="Set status"
          value=""
          disabled={busy || !n}
          onChange={(e) => {
            if (e.target.value) run(() => bulkSetStatus(ids, e.target.value as LibraryStatus), describeBulkResult)
          }}
        >
          <option value="">Status…</option>
          {LIBRARY_STATUSES.map((s) => <option key={s} value={s}>{statusLabel(s)}</option>)}
        </select>
      </div>
      <div className="bar-group">
        <select
          aria-label="Lists"
          value=""
          disabled={busy || !n}
          onChange={(e) => {
            const [action, t] = e.target.value.split(':')
            if (t) run(() => bulkSetTag(ids, t as LibraryListTag, action === 'add'), describeBulkResult)
          }}
        >
          <option value="">Lists…</option>
          <optgroup label="Add to list">
            {LIBRARY_LIST_TAGS.map((t) => <option key={t} value={`add:${t}`}>Add to {tagLabel(t)}</option>)}
          </optgroup>
          <optgroup label="Remove from list">
            {LIBRARY_LIST_TAGS.map((t) => <option key={t} value={`remove:${t}`}>Remove from {tagLabel(t)}</option>)}
          </optgroup>
        </select>
      </div>
      <div className="bar-group">
        <select
          aria-label="Series"
          value={seriesChoice}
          disabled={busy || !n}
          onChange={(e) => {
            const v = e.target.value
            if (v === NEW_SERIES || v === '') setSeriesChoice(v)
            else askSeries(v === '0' ? '' : (seriesList.find((x) => String(x.id) === v)?.name ?? 'that series'), { series_id: Number(v) })
          }}
        >
          <option value="">Series…</option>
          <option value="0">No series</option>
          {seriesList.map((x) => <option key={x.id} value={String(x.id)}>{x.name}</option>)}
          <option value={NEW_SERIES}>+ New series…</option>
        </select>
        {seriesChoice === NEW_SERIES && (
          <>
            <input aria-label="New series name" value={newSeriesName} maxLength={300} placeholder="Series name"
              onChange={(e) => setNewSeriesName(e.target.value)} />
            <button type="button" disabled={busy || !n || !newSeriesName.trim()}
              onClick={() => askSeries(`“${newSeriesName.trim()}”`, { new_series_name: newSeriesName.trim() })}>
              Create and add
            </button>
          </>
        )}
      </div>
      </div>}
      {phone && editReason}
      <div className="bar-cluster">
      {canTranslate && (
        <div className="bar-group">
          <select
            aria-label="Queue step"
            value={queueStep}
            disabled={busy || !n}
            onChange={(e) => setQueueStep(e.target.value as AddStep)}
          >
            {(['transcribe', 'translate', 'export', 'all'] as const).map((s) => (
              <option key={s} value={s}>{ADD_STEP_LABELS[s]}</option>
            ))}
          </select>
          <label>
            <input type="checkbox" checked={queueTonight} disabled={busy || !n} onChange={(e) => setQueueTonight(e.target.checked)} /> Tonight
          </label>
          <button type="button" disabled={busy || !n} onClick={addToQueue}>Add to queue</button>
          {(queueStep === 'transcribe' || queueStep === 'all') && <span className="muted">{QUEUE_REPLACES_LINES}</span>}
        </div>
      )}
      <div className="bar-group">
        {canTranslate && (
          <button
            type="button"
            disabled={!toTranslate.length || translate.active}
            aria-describedby={!toTranslate.length ? 'translate-needs' : undefined}
            onClick={startTranslate}
          >
            Translate {toTranslate.length}
          </button>
        )}
        {phone && translateReason}
        {local && (
          <button
            type="button"
            disabled={!toExport.length || exporter.active}
            aria-describedby={!toExport.length ? 'export-needs' : undefined}
            onClick={() => void exporter.start(() => startExport(toExport, undefined, withOriginals))}
          >
            Export .zip ({toExport.length})
          </button>
        )}
        {local && (
          <label className="muted" title={ORIGINALS_HELP}>
            <input type="checkbox" checked={withOriginals} onChange={(e) => setWithOriginals(e.target.checked)} />{' '}
            {ORIGINALS_LABEL}
          </label>
        )}
        {phone && exportReason}
      </div>
      </div>
      {local && (
        <div className="bar-cluster bar-danger">
          <button
            type="button"
            className={buttonClass('danger')}
            disabled={busy || !n}
            onClick={() => {
              closeMenu(false)
              setDeleting(true)
            }}
          >
            Delete…
          </button>
        </div>
      )}
    </div>
  )

  const statusLines = (
    <>
      <AdminJobLine job={translate} busyText="Translating…" />
      {noKeyNote && (
        <p className="muted" role="status" data-testid="translate-no-key">
          {noKeyNote} <a href={routeHref({ name: 'settings' })}>Add a key in Settings</a>
        </p>
      )}
      {translateMsg ? <p className="error" role="alert">{translateMsg}</p> : <ErrorBanner error={translate.startError} />}
      {skips && <p className="muted">{skips}</p>}
      {queueMsg && (
        <p role="status" data-testid="queue-add-result">
          {queueMsg} <a href={routeHref({ name: 'jobs' })}>Queue</a>
        </p>
      )}
      <ErrorBanner error={queueError} />
      {local && <AdminJobLine job={exporter} busyText="Exporting…" artifact="export" showLink={exporter.done} />}
      {local && <ErrorBanner error={exporter.startError} describe={PC_ONLY_ERR} />}
      {pendingSeries?.series.confirm_share && (
        <ShareConfirm question={pendingSeries.text} busy={busy} onConfirm={confirmSeries} onCancel={() => setPendingSeries(null)} />
      )}
      {pendingSeries && !pendingSeries.series.confirm_share && (
        <div role="alertdialog" aria-label="Confirm series change" data-testid="series-confirm">
          <p>{pendingSeries.text}</p>
          <div className="actions">
            <button type="button" disabled={busy} onClick={confirmSeries}>Confirm</button>
            <button type="button" className={buttonClass('ghost')} onClick={() => { setPendingSeries(null); setSeriesChoice('') }}>Cancel</button>
          </div>
        </div>
      )}
      {deleting && local && (
        <TypedConfirm
          word="DELETE"
          exact
          autoFocus
          action={`Delete ${n}`}
          busy={busy}
          onConfirm={remove}
          onCancel={() => setDeleting(false)}
        >
          <p>Delete {n} title{n === 1 ? '' : 's'} with lines and files. Can’t be undone.</p>
        </TypedConfirm>
      )}
      {result && <p role="status" data-testid="bulk-result">{result}</p>}
      <ErrorBanner error={adminError} />
      <ErrorBanner error={deleteError} describe={PC_ONLY_ERR} />
    </>
  )

  if (phone) {
    return (
      <section className="selection-bar phone" aria-label="Selection">
        <div className="bar-row">
          <strong data-testid="selected-count">{n} selected</strong>
          <details
            ref={menuRef}
            className="bar-menu"
            open={menuOpen}
            onToggle={(e) => setMenuOpen(e.currentTarget.open)}
            onKeyDown={(e) => {
              if (e.currentTarget.open && e.key === 'Escape') {
                e.stopPropagation()
                closeMenu(true)
              }
            }}
          >
            <summary ref={summaryRef}>Actions</summary>
            <div className="bar-menu-body">
              {actions}
              <button type="button" className="link" onClick={() => { closeMenu(true); onClear() }}>Clear</button>
            </div>
          </details>
          <button type="button" onClick={onDone}>Done</button>
        </div>
        {statusLines}
      </section>
    )
  }

  return (
    <section className="selection-bar wide" aria-label="Selection">
      <div className="bar-row">
        <div className="bar-count">
          <strong data-testid="selected-count">{n} selected</strong>
          <button type="button" className="link" onClick={onClear}>Clear</button>
        </div>
        {actions}
      </div>
      {(translateReason || exportReason || editReason) && <div className="bar-hints">{translateReason}{exportReason}{editReason}</div>}
      {statusLines}
    </section>
  )
}
