/*
 * The Queue card on the Jobs page: titles and steps lined up to run one at a
 * time, now or once at a set time. The server owns the queue and starts each
 * item through the stage's own start path; this card only edits the list and
 * the run controls. A caller without jobs.start (403) or an older server
 * (404) sees no card.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'

import { hasStatus } from '../../api/client'
import {
  addQueueAllSteps, addQueueItem, cancelQueueItem, clearFinishedQueueItems, holdQueueItem, resumeQueueItem, getQueue, moveQueueItem, pauseQueue, removeQueueItem, retryQueueItem,
  getQueueStepSettings, setQueueItemTonight, setQueueNight, setQueuePolicy, setQueueSchedule, startQueue,
} from '../../api/queue'
import { getTranslateConfig } from '../../api/translateStage'
import { Badge } from '../../components/Badge'
import { SettingsMentions } from '../../components/SettingLink'
import { ConfirmButton } from '../../components/ConfirmButton'
import { ErrorBanner } from '../../components/ErrorBanner'
import { withoutExceptionNames } from '../../components/errorMessages'
import { Field } from '../../components/Field'
import { Section } from '../../components/Section'
import { Toggle } from '../../components/Toggle'
import { humanize } from '../../components/labels'
import { ButtonLink } from '../../components/Button'
import { buttonClass } from '../../components/uiClasses'
import { routeHref } from '../../router'
import type {
  QueueItem, QueueSettingEdits, QueueSettingField, QueueSettingValue, QueueState, QueueStep, QueueStepSettings,
} from '../../types/queue'
import {
  ADD_STEP_LABELS, HHMM, STEP_HELP, changedEdits, STEP_LABELS, canRemove, canRetry, finishedCount, itemName, queueSummary, rulesSummary, runStateText, scheduleText,
  type AddStep, savedSettingValue, settingsStage, queueStatusLabel, statusTone, translateCostNote,
} from './queueModel'
import { useInterval } from '../../hooks/useInterval'

// Fast while something runs, so a finished item shows up without a reload.
const ACTIVE_POLL_MS = 5000
const IDLE_POLL_MS = 30000
const SEARCHABLE_TITLES = 30
// A long queue shows this many rows first, so the page doesn't scroll on for screens.
const SHOWN_ITEMS = 20

type Props = {
  titles: ReadonlyMap<number, string>
  /** Each change opens the queue on its add form (the page's + Add to queue). */
  addSignal?: number
  /** Whether this viewer is shown the queue at all, so the page offers + Add to queue only then. */
  onShown?: (shown: boolean) => void
  /** The page's own read failed and its banner says so: no second one here. */
  pageFailed?: boolean
  /** Counts the page's Retry presses; each one reads again. */
  retries?: number
}

export function JobQueue({ titles, addSignal = 0, onShown, pageFailed = false, retries = 0 }: Props) {
  const [queue, setQueue] = useState<QueueState | null>(null)
  const [hidden, setHidden] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)
  const [dramaId, setDramaId] = useState('')
  const [titleFilter, setTitleFilter] = useState('')
  const [step, setStep] = useState<AddStep>('transcribe')
  const [costNote, setCostNote] = useState<string | null>(null)
  // This queued step's own changes to the title's saved settings; the title itself is never changed.
  const [edits, setEdits] = useState<QueueSettingEdits>({})
  const [fields, setFields] = useState<QueueSettingField[]>([])
  const [time, setTime] = useState('')
  const [tonight, setTonight] = useState(false)
  // The night window being edited; null shows the saved one.
  const [night, setNight] = useState<{ start: string; end: string } | null>(null)
  const [showAll, setShowAll] = useState(false)
  const refocus = useRef<string | null>(null)
  const titleSelect = useRef<HTMLSelectElement>(null)

  // Kept apart from `error` so the next good read clears it without hiding a refused action's reason.
  const [loadError, setLoadError] = useState<unknown>(null)
  const load = useCallback(() => {
    getQueue().then(
      (q) => { setQueue(q); setHidden(false); setLoadError(null) },
      (e) => {
        if (hasStatus(e, 403, 404)) setHidden(true)
        else setLoadError(e)
      },
    )
  }, [])

  useEffect(load, [load, retries])
  const shownToViewer = !hidden && queue !== null
  useEffect(() => { onShown?.(shownToViewer) }, [onShown, shownToViewer])
  const active = queue?.state === 'running' || !!queue?.items.some((i) => i.status === 'running')
  // A run that starts opens the fold, so its progress is in view; the viewer may fold it again.
  const [runStarts, setRunStarts] = useState({ active: false, count: 0 })
  if (runStarts.active !== active) setRunStarts({ active, count: runStarts.count + (active ? 1 : 0) })
  useEffect(() => {
    if (addSignal > 0) titleSelect.current?.focus()
  }, [addSignal])
  useInterval(load, active ? ACTIVE_POLL_MS : IDLE_POLL_MS, { pauseWhenHidden: true })
  // The poll skips hidden ticks, so catch up at once on return instead of showing a stale queue until the next one.
  useEffect(() => {
    const onVisible = () => { if (!document.hidden) load() }
    document.addEventListener('visibilitychange', onVisible)
    return () => document.removeEventListener('visibilitychange', onVisible)
  }, [load])

  // Before adding a Translate item, say which engine it will use and whether it costs money.
  const [seenCost, setSeenCost] = useState({ dramaId, step })
  if (seenCost.dramaId !== dramaId || seenCost.step !== step) {
    setSeenCost({ dramaId, step })
    setCostNote(null)
  }
  useEffect(() => {
    const id = Number(dramaId)
    if ((step !== 'translate' && step !== 'all') || !id) return
    let live = true
    getTranslateConfig(id).then(
      (c) => {
        if (!live) return
        const engine = c.engines.find((e) => e.name === c.translation_engine)
        const label = humanize('engine', c.translation_engine)
        // The engine list's `free` is false for Gemini even on its free tier, which this map knows about.
        setCostNote(translateCostNote(label, c.cap_applies_by_engine[c.translation_engine] !== false, c.monthly_cap_usd ?? 0, engine?.price_unknown))
      },
      () => undefined,
    )
    return () => { live = false }
  }, [dramaId, step])

  // Keyboard reordering: the moved item's button keeps focus.
  useLayoutEffect(() => {
    const key = refocus.current
    if (!key) return
    refocus.current = null
    const el = document.querySelector<HTMLButtonElement>(`[data-queue-focus="${key}"]`)
    if (el && !el.disabled) el.focus()
    else document.querySelector<HTMLButtonElement>(`[data-queue-focus^="${key.split(':')[0]}:"]:not(:disabled)`)?.focus()
  }, [queue])

  /** True when the server took the change; what was typed for a refused one stays. */
  async function act(action: () => Promise<QueueState>): Promise<boolean> {
    setBusy(true)
    try {
      setQueue(await action())
      setError(null)
      return true
    } catch (e) {
      setError(e)
      return false
    } finally {
      setBusy(false)
    }
  }

  if (hidden) return null
  if (queue === null) return loadError && !pageFailed ? <ErrorBanner error={loadError} /> : null
  const items = queue.items
  const full = items.length >= queue.max_items
  const sched = scheduleText(queue.schedule)
  const done = finishedCount(items)
  const shown = showAll ? items : items.slice(0, SHOWN_ITEMS)
  const sortedTitles = [...titles.entries()].sort((a, b) => a[1].localeCompare(b[1]))
  const needle = titleFilter.trim().toLowerCase()
  // The picked title stays listed so narrowing the filter never silently changes the selection.
  const titleOptions = needle
    ? sortedTitles.filter(([id, name]) => String(id) === dramaId || name.toLowerCase().includes(needle))
    : sortedTitles

  const add = () => {
    const id = Number(dramaId)
    if (!id) return
    const request = step === 'all'
      ? () => addQueueAllSteps(id, tonight)
      : () => addQueueItem(id, step, changedEdits(fields, edits), tonight)
    void act(request).then((ok) => { if (ok) setEdits({}) })
  }
  const move = (item: QueueItem, dir: 'up' | 'down') => {
    refocus.current = `${item.id}:${dir}`
    void act(() => moveQueueItem(item.id, dir))
  }

  return (
    <section className="queue-section" aria-label="Queue">
      {!pageFailed && <ErrorBanner error={loadError} />}
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
      <Section title="Queue" summary={queueSummary(queue)} defaultOpen={items.length > 0} openSignal={addSignal + runStarts.count}>
      {runStateText(queue) && <p className="muted" data-testid="queue-state">{runStateText(queue)}</p>}
      <Section title="How the queue works">
        <p className="muted">Line up steps for your titles and they start by themselves and run one at a time, unless the queue is paused or has a start time.</p>
        {queue.can_control && (
          <>
            <p className="muted">Start at: once, at this time on the PC's clock. If Baihe is off then, the start shows as missed and nothing runs on its own.</p>
            <p className="muted">Stop the queue when an item fails: off, a failed item is marked and the next one starts. Skipped and cancelled items never stop the queue.</p>
          </>
        )}
        <p className="muted">Tonight: the item waits for the night hours and starts once no one has used this PC's keyboard or mouse for 10 minutes. Run now puts it back in line.</p>
      </Section>
      {queue.notice && <p className="queue-notice" role="status">{queue.notice}</p>}

      {queue.schedule?.missed && queue.can_control ? (
        <div className="queue-missed" role="status" data-testid="queue-missed">
          <span>{sched}</span>
          <div className="queue-row">
            <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy} onClick={() => void act(startQueue)}>
              Start now
            </button>
            <button type="button" className={buttonClass('ghost', 'sm')} disabled={busy} onClick={() => void act(() => setQueueSchedule(null))}>
              Dismiss
            </button>
          </div>
        </div>
      ) : sched && <p className="muted" data-testid="queue-schedule">{sched}</p>}

      {items.length === 0 ? (
        <p className="muted" data-testid="queue-empty">No steps yet. Add one below.</p>
      ) : (
        <ol className={showAll ? 'queue-items scroll-box' : 'queue-items'} aria-label="Queue items" data-testid="queue-items" tabIndex={showAll ? 0 : undefined}>
          {shown.map((item, n) => (
            <QueueRow
              key={item.id}
              item={item}
              first={n === 0}
              last={n === shown.length - 1}
              busy={busy}
              monthlyCap={queue.monthly_cap_usd}
              onMove={move}
              onRemove={() => void act(() => removeQueueItem(item.id))}
              onRetry={() => void act(() => retryQueueItem(item.id))}
              onHold={() => void act(() => holdQueueItem(item.id))}
              onResume={() => void act(() => resumeQueueItem(item.id))}
              onCancel={() => void act(() => cancelQueueItem(item.id))}
              onTonight={(on) => void act(() => setQueueItemTonight(item.id, on))}
            />
          ))}
        </ol>
      )}
      {items.length > SHOWN_ITEMS && (
        <div className="queue-row">
          <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => setShowAll(!showAll)}>
            {showAll ? 'Show fewer' : `Show more (${items.length - SHOWN_ITEMS} more)`}
          </button>
        </div>
      )}

      {titles.size > SEARCHABLE_TITLES && (
        <input type="search" aria-label="Filter titles" placeholder="Filter titles" value={titleFilter} onChange={(e) => setTitleFilter(e.target.value)} />
      )}
      <div className="queue-add" role="group" aria-label="Add to queue">
        <Field label="Title">
          <select ref={titleSelect} className="w-md" value={dramaId} onChange={(e) => { setDramaId(e.target.value); setEdits({}) }}>
            <option value="">Pick a title</option>
            {titleOptions.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
          </select>
        </Field>
        <Field label="Step">
          <select className="w-md" value={step} onChange={(e) => { setStep(e.target.value as AddStep); setEdits({}) }}>
            {(Object.keys(ADD_STEP_LABELS) as AddStep[]).map((s) => <option key={s} value={s}>{ADD_STEP_LABELS[s]}</option>)}
          </select>
        </Field>
        <Field label="Tonight">
          <Toggle checked={tonight} onChange={setTonight} />
        </Field>
        <button type="button" className={buttonClass('secondary')} disabled={busy || !dramaId || full} onClick={add}>
          Add to queue
        </button>
      </div>
      <p className="muted queue-help" data-testid="queue-step-help">
        {STEP_HELP[step]}{(step === 'translate' || step === 'all') && costNote ? <> <SettingsMentions text={costNote} /></> : null}
      </p>
      {Number(dramaId) > 0 && step !== 'all' && (
        <SavedSettings
          dramaId={Number(dramaId)}
          step={step}
          edits={edits}
          onFields={setFields}
          onEdit={(key, value) => setEdits((cur) => {
            const next = { ...cur }
            if (value === undefined) delete next[key]
            else next[key] = value
            return next
          })}
          onReset={() => setEdits({})}
        />
      )}
      {full && <p className="muted">The queue holds at most {queue.max_items} items. Clear finished items first.</p>}

      {queue.can_control ? (
        <div className="queue-controls" role="group" aria-label="Run the queue">
          <div className="queue-row">
            {queue.state === 'running' ? (
              <button type="button" className={buttonClass('secondary')} disabled={busy} onClick={() => void act(pauseQueue)}>
                Pause
              </button>
            ) : items.some((item) => item.status === 'waiting') && (
              <button type="button" className={buttonClass('primary')} disabled={busy} onClick={() => void act(startQueue)}>
                Start queue now
              </button>
            )}
          </div>
          <Section title="Schedule and rules" summary={rulesSummary(queue)} storageKey="jobs.queue.rules">
            <div className="queue-row">
              <Field label="Start at">
                <input type="time" value={time} onChange={(e) => setTime(e.target.value)} />
              </Field>
              <button
                type="button"
                className={buttonClass('secondary')}
                disabled={busy || !HHMM.test(time)}
                onClick={() => void act(() => setQueueSchedule(time))}
              >
                Set start time
              </button>
              {queue.schedule && !queue.schedule.missed && (
                <button type="button" className={buttonClass('ghost')} disabled={busy} onClick={() => void act(() => setQueueSchedule(null))}>
                  Clear start time
                </button>
              )}
            </div>
            <div className="queue-row" role="group" aria-label="Night hours">
              <Field label="Night from">
                <input type="time" value={night?.start ?? queue.night.start} onChange={(e) => setNight({ start: e.target.value, end: night?.end ?? queue.night.end })} />
              </Field>
              <Field label="Night until">
                <input type="time" value={night?.end ?? queue.night.end} onChange={(e) => setNight({ start: night?.start ?? queue.night.start, end: e.target.value })} />
              </Field>
              {night && (
                <button
                  type="button"
                  className={buttonClass('secondary')}
                  disabled={busy || !HHMM.test(night.start) || !HHMM.test(night.end) || night.start === night.end}
                  onClick={() => void act(() => setQueueNight({ ...night, self_check: queue.night.self_check })).then((ok) => { if (ok) setNight(null) })}
                >
                  Save night hours
                </button>
              )}
            </div>
            <div className="setting-list">
              <Field label="Nightly self-check" help="Once a night, when nothing runs: a short test of transcription, comic reading and the translation key. You get an alert only when the same part fails two nights in a row.">
                <Toggle checked={queue.night.self_check} disabled={busy}
                  onChange={(on) => void act(() => setQueueNight({ start: queue.night.start, end: queue.night.end, self_check: on }))} />
              </Field>
              <Field label="Stop the queue when an item fails">
                <Toggle checked={queue.stop_on_failure} disabled={busy} onChange={(on) => void act(() => setQueuePolicy({ stop_on_failure: on }))} />
              </Field>
              <Field label="Run a transcription beside an online translation">
                <Toggle checked={queue.overlap_online_translate} disabled={busy} onChange={(on) => void act(() => setQueuePolicy({ overlap_online_translate: on }))} />
              </Field>
            </div>
          </Section>
        </div>
      ) : (
        <p className="muted">Only an admin can start, pause or schedule the whole queue. You can pause or cancel your own items.</p>
      )}

      {done > 0 && (
        <div className="queue-row">
          <button type="button" className={buttonClass('ghost', 'sm')} disabled={busy} onClick={() => void act(clearFinishedQueueItems)}>
            Clear finished ({done})
          </button>
        </div>
      )}
      </Section>
    </section>
  )
}

type SavedProps = {
  dramaId: number
  step: QueueStep
  edits: QueueSettingEdits
  onFields: (fields: QueueSettingField[]) => void
  onEdit: (key: string, value: QueueSettingValue | undefined) => void
  onReset: () => void
}

/**
 * What the queued step will use for the chosen title, read from the server's own resolver. A Transcribe
 * step's settings can be changed here for that queued step only; the title's saved settings stay as they are.
 * The rows a Translate or Export step's controls replace are left out, so the cost line and the monthly cap stay readable.
 */
function SavedSettings({ dramaId, step, edits, onFields, onEdit, onReset }: SavedProps) {
  const [open, setOpen] = useState(false)
  const [data, setData] = useState<QueueStepSettings | null>(null)
  const [error, setError] = useState<unknown>(null)

  const [seenKey, setSeenKey] = useState({ open, dramaId, step, onFields })
  if (seenKey.open !== open || seenKey.dramaId !== dramaId || seenKey.step !== step || seenKey.onFields !== onFields) {
    setSeenKey({ open, dramaId, step, onFields })
    setData(null)
    setError(null)
  }
  useEffect(() => {
    // The parent's setter, so it stays out of the render-time reset above.
    onFields([])
    if (!open) return
    let live = true
    getQueueStepSettings(dramaId, step).then(
      (d) => { if (live) { setData(d); onFields(d.fields ?? []) } },
      (e) => { if (live) setError(e) },
    )
    return () => { live = false }
  }, [open, dramaId, step, onFields])

  // A changed model or batch size re-prices the cost row; the controls stay as they are.
  const ownModel = typeof edits.model === 'string' ? edits.model : undefined
  const ownBatch = typeof edits.batch_size === 'number' && edits.batch_size >= 1 && edits.batch_size <= 90 ? edits.batch_size : undefined
  const loaded = data !== null
  const repriced = useRef(false)
  useEffect(() => {
    if (!loaded || step !== 'translate') return
    // The first read already priced the saved values.
    if (ownModel === undefined && ownBatch === undefined && !repriced.current) return
    repriced.current = ownModel !== undefined || ownBatch !== undefined
    let live = true
    getQueueStepSettings(dramaId, step, { model: ownModel, batchSize: ownBatch }).then(
      (d) => { if (live) setData((cur) => (cur ? { ...cur, rows: d.rows } : cur)) },
      () => undefined,
    )
    return () => { live = false }
  }, [loaded, dramaId, step, ownModel, ownBatch])

  const where = settingsStage(step)
  const fieldList = data?.fields ?? []
  const editable = fieldList.length > 0
  const controlLabels = new Set(fieldList.map((f) => f.label))
  // A Transcribe step shows its controls alone; the other steps keep the rows no control covers.
  const rows = !editable ? (data?.rows ?? []) : step === 'transcribe' ? [] : (data?.rows ?? []).filter((r) => !controlLabels.has(r.label))
  const changes = Object.keys(changedEdits(fieldList, edits) ?? {}).length
  return (
    <Section title="Saved settings for this step" onToggle={setOpen}>
      <ErrorBanner error={error} />
      {data && editable && (
        <div className="queue-settings-edit" data-testid="queue-edit-settings" role="group" aria-label="Settings for this queued step">
          <p className="muted">
            Starts at the title's saved settings. Changes here apply to this queued step only; the title keeps its own.
          </p>
          <div className="queue-settings-grid">
            {fieldList.map((f) => (
              <SettingControl key={f.key} field={f} value={f.key in edits ? edits[f.key] : f.value}
                onChange={(v) => onEdit(f.key, v === f.value ? undefined : v)} />
            ))}
          </div>
          {changes > 0 && (
            <div className="queue-row">
              <span className="muted" role="status">{changes === 1 ? '1 change' : `${changes} changes`} for this step</span>
              <button type="button" className={buttonClass('ghost', 'sm')} onClick={onReset}>Use saved settings</button>
            </div>
          )}
        </div>
      )}
      {data && rows.length > 0 && (
        <dl className="queue-settings" data-testid="queue-saved-settings">
          {rows.map((r) => (
            <div key={r.label} className="queue-setting"><dt>{r.label}</dt><dd>{savedSettingValue(r)}</dd></div>
          ))}
        </dl>
      )}
      <ButtonLink href={routeHref({ name: 'drama', id: dramaId, stage: where.stage })} size="sm">
        Change in the title's {where.label} stage
      </ButtonLink>
    </Section>
  )
}

function SettingControl({ field, value, onChange }: {
  field: QueueSettingField
  value: QueueSettingValue
  onChange: (v: QueueSettingValue) => void
}) {
  const help = field.locked ?? undefined
  if (field.kind === 'toggle') {
    return (
      <Field label={field.label} help={help}>
        <Toggle checked={value === true} disabled={!!field.locked} onChange={onChange} />
      </Field>
    )
  }
  if (field.kind === 'number') {
    return (
      <Field label={field.label} help={field.locked ?? (field.min !== null && field.max !== null ? `${field.min} to ${field.max}` : undefined)}>
        <input
          type="number" disabled={!!field.locked} inputMode="numeric" step={1} min={field.min ?? undefined} max={field.max ?? undefined}
          value={String(value)}
          onChange={(e) => { if (e.target.value !== '' && Number.isInteger(Number(e.target.value))) onChange(Number(e.target.value)) }}
        />
      </Field>
    )
  }
  return (
    <Field label={field.label} help={help}>
      <select value={String(value)} disabled={!!field.locked} onChange={(e) => onChange(e.target.value)}>
        {field.options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    </Field>
  )
}

type RowProps = {
  item: QueueItem
  first: boolean
  last: boolean
  busy: boolean
  monthlyCap: number
  onMove: (item: QueueItem, dir: 'up' | 'down') => void
  onRemove: () => void
  onRetry: () => void
  onHold: () => void
  onResume: () => void
  onCancel: () => void
  onTonight: (on: boolean) => void
}

export function QueueRow({ item, first, last, busy, monthlyCap, onMove, onRemove, onRetry, onHold, onResume, onCancel, onTonight }: RowProps) {
  const name = itemName(item)
  const waiting = item.status === 'waiting'
  return (
    <li className="queue-item" data-testid={`queue-item-${item.id}`}>
      <div className="queue-item-head">
        <a href={routeHref({ name: 'drama', id: item.drama_id, stage: null })}>{item.title}</a>
        <span>{STEP_LABELS[item.step]}</span>
        <Badge tone={item.held ? 'warn' : statusTone(item.status)}>{item.held ? 'Paused' : queueStatusLabel(item.status)}</Badge>
        {item.tonight && waiting && <Badge tone="info">Tonight</Badge>}
      </div>
      {item.reason && <p className={item.status === 'failed' ? 'error' : 'muted'}>{withoutExceptionNames(item.reason)}</p>}
      {item.changed_settings.length > 0 && (
        <p className="muted" data-testid={`queue-item-changes-${item.id}`}>
          Changed for this step: {item.changed_settings.map((r) => `${r.label} ${r.value}`).join(', ')}
        </p>
      )}
      {item.step === 'translate' && item.engine && item.status === 'waiting' && (
        <p className="muted"><SettingsMentions text={translateCostNote(humanize('engine', item.engine), item.paid, monthlyCap, item.engine === 'openai_compatible')} /></p>
      )}
      {item.step === 'export' && item.status === 'done' && (
        <p><a href={`/api/artifacts/dramas/${item.drama_id}/subtitle`} download>Download subtitles</a></p>
      )}
      {item.mine && (
        <div className="queue-row queue-item-actions">
          <button type="button" className={buttonClass('secondary')} data-queue-focus={`${item.id}:up`}
            aria-label={`Move up ${name}`} disabled={busy || first} onClick={() => onMove(item, 'up')}>
            Move up
          </button>
          <button type="button" className={buttonClass('secondary')} data-queue-focus={`${item.id}:down`}
            aria-label={`Move down ${name}`} disabled={busy || last} onClick={() => onMove(item, 'down')}>
            Move down
          </button>
          {item.status === 'waiting' && (
            item.held ? (
              <button type="button" className={buttonClass('secondary')} aria-label={`Resume ${name}`} disabled={busy} onClick={onResume}>
                Resume
              </button>
            ) : (
              <button type="button" className={buttonClass('secondary')} aria-label={`Pause ${name}`} disabled={busy} onClick={onHold}>
                Pause
              </button>
            )
          )}
          {waiting && (
            item.tonight ? (
              <button type="button" className={buttonClass('secondary')} aria-label={`Run now ${name}`} disabled={busy} onClick={() => onTonight(false)}>
                Run now
              </button>
            ) : !item.page_run && (
              <button type="button" className={buttonClass('secondary')} aria-label={`Run tonight ${name}`} disabled={busy} onClick={() => onTonight(true)}>
                Run tonight
              </button>
            )
          )}
          {(item.status === 'waiting' || item.status === 'running') && (
            <ConfirmButton name={name} label="Cancel…" verb="cancel" confirmLabel="Confirm cancel" busy={busy} onConfirm={onCancel} />
          )}
          {canRetry(item) && (
            <button type="button" className={buttonClass('secondary')} aria-label={`Retry ${name}`} disabled={busy} onClick={onRetry}>
              Retry
            </button>
          )}
          {canRemove(item) && (
            <ConfirmButton name={name} label="Remove…" verb="remove" confirmLabel="Confirm remove" busy={busy} onConfirm={onRemove} />
          )}
        </div>
      )}
    </li>
  )
}
