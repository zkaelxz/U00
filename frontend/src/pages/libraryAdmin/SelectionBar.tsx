import { useRef, useState } from 'react'
import { flushSync } from 'react-dom'

import { ApiError } from '../../api/client'
import { addQueueBulk } from '../../api/queue'
import { listAllSeries, type SeriesListItem } from '../../api/series'
import { bulkDelete, bulkSetSeries, bulkSetStatus, bulkSetTag, bulkTranslate, startExport, type BulkSeries } from '../../api/libraryAdmin'
import type { DramaSummary } from '../../api/types'
import { DisabledReason } from '../../components/DisabledReason'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { ShareConfirm } from '../../components/ShareConfirm'
import { Sheet } from '../../components/Sheet'
import { Toggle } from '../../components/Toggle'
import { TypedConfirm } from '../../components/TypedConfirm'
import { routeHref } from '../../router'
import { useCancellableEffect } from '../../hooks/useCancellableEffect'
import { buttonClass } from '../../components/uiClasses'
import { useHolds } from '../../hooks/useHolds'
import type { PcMode } from '../../hooks/usePcOnly'
import { usePublishedHeight } from '../../hooks/usePublishedHeight'
import { statusLabel, tagLabel } from '../../labels'
import { NEW_SERIES } from '../workspace/detailsForm'
import {
  ADMIN_JOB_IDS, LIBRARY_LIST_TAGS, LIBRARY_STATUSES, type LibraryListTag, type LibraryStatus,
} from '../../types/libraryAdmin'
import { ADD_STEP_LABELS, QUEUE_REPLACES_LINES, type AddStep } from '../jobs/queueModel'
import { AdminJobLine } from './AdminJobLine'
import {
  EXPORT_NEEDS, ORIGINALS_HELP, ORIGINALS_LABEL, TRANSLATE_NEEDS, actionsTitle, describeBulkResult, describeDeleteResult, describeNoKeySkips, describeQueueAdd, describeTranslateSkips,
  exportableIds, shareQuestion, titleOf, translatableIds,
} from './libraryAdmin'
import { useAdminJob, type AdminJob } from './useAdminJob'

type Props = {
  selected: DramaSummary[]
  // Every loaded drama (names for dramas already gone from the selection).
  items: DramaSummary[]
  pc: PcMode
  phone: boolean
  // Too narrow for the actions: they are in a sheet behind one button.
  compact: boolean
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

/** The bar shown while at least one drama is selected (desktop), or in select mode (phone). */
export function SelectionBar({
  selected, items, pc, phone, compact, exporter, onClear, onDone, onChanged, onDeleted, onResult, result,
}: Props) {
  const [busy, setBusy] = useState(false)
  // admin.library calls (status, lists): default error copy.
  const [adminError, setAdminError] = useState<unknown>(null)
  // local_only calls (delete): PC-only copy.
  const [deleteError, setDeleteError] = useState<unknown>(null)
  const [deleting, setDeleting] = useState(false)
  const [skips, setSkips] = useState<string | null>(null)
  const [sheet, setSheet] = useState<'actions' | 'queue' | null>(null)
  const [withOriginals, setWithOriginals] = useState(false)
  const [queueStep, setQueueStep] = useState<AddStep>('translate')
  const [queueTonight, setQueueTonight] = useState(false)
  const [queueMsg, setQueueMsg] = useState<string | null>(null)
  const [queueError, setQueueError] = useState<unknown>(null)
  const stepRef = useRef<HTMLSelectElement>(null)
  const barRef = usePublishedHeight('--selbar-h')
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
    closeSheet()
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

  const closeSheet = () => setSheet(null)

  const run = <T,>(call: () => Promise<T>, done: (r: T) => string) => {
    closeSheet()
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
    closeSheet()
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

  // Where a title that Translate or Export can't take yet goes instead. The narrow bar's sheet already shows the queue fields.
  const queueInstead = {
    label: 'Add to queue instead',
    onClick: () => (compact ? stepRef.current?.focus() : setSheet('queue')),
  }

  const startTranslate = () => {
    closeSheet()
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

  // Every button and field is written once; the wide bar and the narrow bar's sheet only place them differently.
  const change = canEdit
    ? (
      <>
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
            <button type="button" className={buttonClass('secondary')} disabled={busy || !n || !newSeriesName.trim()}
              onClick={() => askSeries(`“${newSeriesName.trim()}”`, { new_series_name: newSeriesName.trim() })}>
              Create and add
            </button>
          </>
        )}
      </>
    )
    : null
  const noEdit = <p className="bar-label" id="no-edit-note">{NO_EDIT_NOTE}</p>
  const translateOff = !toTranslate.length && n > 0
  const translateButton = canTranslate && (
    <button type="button" className={buttonClass('secondary')} disabled={!toTranslate.length || translate.active}
            aria-describedby={translateOff ? 'translate-needs' : undefined} onClick={startTranslate}>
      Translate {toTranslate.length}
    </button>
  )
  const translateReason = canTranslate && translateOff && <DisabledReason id="translate-needs" fix={queueInstead}>{TRANSLATE_NEEDS}</DisabledReason>
  const exportOff = !toExport.length && n > 0
  const exportButton = local && (
    <button type="button" className={buttonClass('secondary')} disabled={!toExport.length || exporter.active}
            aria-describedby={exportOff ? 'export-needs' : undefined}
            onClick={() => {
              closeSheet()
              void exporter.start(() => startExport(toExport, undefined, withOriginals))
            }}>
      Export .zip ({toExport.length})
    </button>
  )
  const exportReason = local && exportOff && <DisabledReason id="export-needs" fix={canTranslate ? queueInstead : undefined}>{EXPORT_NEEDS}</DisabledReason>
  const originals = local && (
    <label className="bar-toggle" title={ORIGINALS_HELP}>
      <Toggle checked={withOriginals} onChange={setWithOriginals} /> {ORIGINALS_LABEL}
    </label>
  )
  const queueFields = (
    <>
      <Field label="Step">
        <select ref={stepRef} value={queueStep} disabled={busy || !n} onChange={(e) => setQueueStep(e.target.value as AddStep)}>
          {(['transcribe', 'translate', 'export', 'all'] as const).map((s) => (
            <option key={s} value={s}>{ADD_STEP_LABELS[s]}</option>
          ))}
        </select>
      </Field>
      <label className="bar-toggle">
        <Toggle checked={queueTonight} disabled={busy || !n} onChange={setQueueTonight} /> Tonight
      </label>
      {(queueStep === 'transcribe' || queueStep === 'all') && <p className="muted">{QUEUE_REPLACES_LINES}</p>}
    </>
  )
  const queueSubmit = (variant: 'primary' | 'secondary') => (
    <button type="button" className={buttonClass(variant)} disabled={busy || !n} onClick={addToQueue}>Add {n} to queue</button>
  )
  const deleteButton = local && (
    <button
      type="button"
      className={buttonClass('danger')}
      disabled={busy || !n}
      onClick={() => {
        // The sheet gives the focus back to Actions as it closes, so it closes before the question takes the focus.
        flushSync(closeSheet)
        setDeleting(true)
      }}
    >
      Delete…
    </button>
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

  const clearButton = <button type="button" className={buttonClass('secondary')} onClick={onClear}>Clear</button>

  return (
    <>
      <section ref={barRef} className={phone ? 'selection-bar phone' : 'selection-bar wide'} aria-label="Selection">
        <div className={compact ? 'bar-row' : 'bar-row is-wide'}>
          <strong className="bar-count" data-testid="selected-count">{n} selected</strong>
          {compact ? (
            <>
              <button type="button" className={buttonClass('secondary')} aria-haspopup="dialog" onClick={() => setSheet('actions')}>Actions</button>
              {clearButton}
              {phone && <button type="button" className={buttonClass('secondary')} onClick={onDone}>Done</button>}
            </>
          ) : (
            <>
              {clearButton}
              {change ? (
                <div className="bar-group" role="group" aria-label="Change">
                  <span className="bar-label" aria-hidden="true">Change</span>
                  {change}
                </div>
              ) : noEdit}
              <div className="bar-group bar-end">
                {(canTranslate || local) && (
                  <div className="bar-group" role="group" aria-label="Run">
                    <span className="bar-label" aria-hidden="true">Run</span>
                    {canTranslate && (
                      <div className="bar-cell">
                        <div className="bar-group">
                          {translateButton}
                          <button type="button" className={buttonClass('secondary')} aria-haspopup="dialog" disabled={!n} onClick={() => setSheet('queue')}>
                            Add to queue…
                          </button>
                        </div>
                        {translateReason}
                      </div>
                    )}
                    {local && (
                      <div className="bar-cell">
                        <div className="bar-group">{exportButton}{originals}</div>
                        {exportReason}
                      </div>
                    )}
                  </div>
                )}
                {deleteButton}
              </div>
            </>
          )}
        </div>
        {statusLines}
      </section>
      <Sheet open={compact && sheet === 'actions'} title={actionsTitle(n)} onClose={closeSheet}>
        <div className="bar-sheet">
          {change ? (
            <section aria-label="Change">
              <h3 aria-hidden="true">Change</h3>
              {change}
            </section>
          ) : noEdit}
          {(canTranslate || local) && (
            <section aria-label="Run">
              <h3 aria-hidden="true">Run</h3>
              {translateButton}
              {translateReason}
              {canTranslate && queueFields}
              {canTranslate && queueSubmit('secondary')}
              {exportButton}
              {exportReason}
              {originals}
            </section>
          )}
          {deleteButton}
        </div>
      </Sheet>
      <Sheet open={sheet === 'queue'} title="Add to queue" onClose={closeSheet}>
        {queueFields}
        <div className="actions">{queueSubmit('primary')}</div>
      </Sheet>
    </>
  )
}
