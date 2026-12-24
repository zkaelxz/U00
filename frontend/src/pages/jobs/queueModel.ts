// Pure helpers for the Queue row on the Jobs page (JobQueue.tsx).
import { humanize, type BadgeTone } from '../../components/labels'
import type {
  QueueItem, QueueItemStatus, QueueSchedule, QueueSettingEdits, QueueSettingField, QueueSettingRow, QueueState,
  QueueItemStep, QueueStep,
} from '../../types/queue'
import { STAGE_LABELS, type StageId } from '../workspace/stages'

export const STEP_LABELS: Record<QueueItemStep, string> = {
  download: 'Download',
  transcribe: 'Transcribe',
  translate: 'Translate',
  export: 'Export subtitles',
  names: 'Find names',
  import: 'Import chapters',
  text: 'Prepare the text',
  append: 'Add new chapters',
  lines: 'Make lines',
  follow: 'Wait for the earlier job',
  run_translate: 'Translate',
  run_scanlate: 'Translate pages',
}

// What the Step choice offers: one step, or the whole chain for the title.
export type AddStep = QueueStep | 'all'

export const ADD_STEP_LABELS: Record<AddStep, string> = {
  all: 'All steps', transcribe: STEP_LABELS.transcribe, translate: STEP_LABELS.translate, export: STEP_LABELS.export,
}

export const QUEUE_REPLACES_LINES =
  'Transcribe replaces the current lines of every ticked title (the old ones stay in line History). The queue starts by itself.'

export const STEP_HELP: Record<AddStep, string> = {
  all: "Adds Transcribe, Translate and Export subtitles for the title, in that order, with its saved options. The queue starts by itself unless it is paused or has a start time.",
  transcribe: "Uses the title's saved Transcribe options. Replaces its current lines; the old ones stay in line History.",
  translate: "Uses the title's saved Translate options and engine.",
  export: 'Saves English subtitles (SRT) as the title\'s subtitle download.',
}

const STATUS: Record<QueueItemStatus, { label: string; tone: BadgeTone }> = {
  waiting: { label: 'Waiting', tone: 'neutral' },
  running: { label: 'Running', tone: 'info' },
  done: { label: 'Done', tone: 'ok' },
  failed: { label: 'Failed', tone: 'bad' },
  skipped: { label: 'Skipped', tone: 'warn' },
  interrupted: { label: 'Interrupted', tone: 'warn' },
  cancelled: { label: 'Cancelled', tone: 'warn' },
}

export const queueStatusLabel = (s: QueueItemStatus) => STATUS[s]?.label ?? s
export const statusTone = (s: QueueItemStatus): BadgeTone => STATUS[s]?.tone ?? 'neutral'

const FINISHED: QueueItemStatus[] = ['done', 'failed', 'skipped', 'interrupted', 'cancelled']
const RETRYABLE: QueueItemStatus[] = ['failed', 'skipped', 'interrupted', 'cancelled']

export const isFinished = (i: QueueItem) => FINISHED.includes(i.status)
export const canRetry = (i: QueueItem) => i.mine && RETRYABLE.includes(i.status)
export const canRemove = (i: QueueItem) => i.mine && i.status !== 'running'
export const finishedCount = (items: QueueItem[]) => items.filter((i) => i.mine && isFinished(i)).length
const waitingCount = (items: QueueItem[]) => items.filter((i) => i.status === 'waiting').length

export function itemName(i: QueueItem): string {
  return `${STEP_LABELS[i.step]} ${i.title}`
}

/** Null for an empty idle queue: the list below already says there are no steps, so a second "nothing" line would repeat it. */
export function runStateText(q: QueueState): string | null {
  if (q.state === 'running') return 'Running: one item at a time.'
  if (q.state === 'paused') return 'Paused: no new item starts. A running one finishes.'
  if (waitingCount(q.items)) return q.schedule && !q.schedule.missed ? 'Waiting for the start time.' : 'Not running.'
  return q.items.length ? 'Nothing waiting.' : null
}

/** The folded Queue row's one line: run state, how many wait, and a pending start time. */
export function queueSummary(q: QueueState): string {
  const waiting = waitingCount(q.items)
  const state = q.state === 'running' ? 'Running' : q.state === 'paused' ? 'Paused' : null
  const start = q.schedule && !q.schedule.missed ? `starts at ${q.schedule.time}` : q.schedule?.missed ? 'start time missed' : null
  return [state, waiting ? `${waiting} waiting` : 'Nothing waiting', start].filter(Boolean).join(' · ')
}

/** The folded "Schedule and rules" line: the night hours, then whichever rules are on. */
export function rulesSummary(q: QueueState): string {
  return [
    `Night ${q.night.start} to ${q.night.end}`,
    q.night.self_check ? 'self-check on' : null,
    q.stop_on_failure ? 'stops when an item fails' : null,
    q.overlap_online_translate ? 'transcribes beside online translation' : null,
  ].filter(Boolean).join(' · ')
}

export function scheduleText(s: QueueSchedule | null, now: Date = new Date()): string | null {
  if (!s) return null
  if (s.missed) return `Missed: the start at ${s.time} passed while Baihe was off. Start now?`
  const at = new Date(s.start_at * 1000)
  const sameDay = at.toDateString() === now.toDateString()
  return `Starts once at ${s.time} ${sameDay ? 'today' : 'tomorrow'}, on this PC's clock.`
}

export const HHMM = /^([01][0-9]|2[0-3]):[0-5][0-9]$/

// The plain cost line next to a Translate item: which engine, and that it
// spends money, capped by the Spending settings.
export function translateCostNote(engineLabel: string, paid: boolean, monthlyCap: number, priceUnknown = false): string {
  // Engine descriptions end with a full stop; the sentence supplies its own.
  engineLabel = engineLabel.replace(/\.+$/, '')
  if (!paid) return `Uses ${engineLabel}, which is free.`
  if (priceUnknown) return `Uses ${engineLabel}, whose price isn't known, so no spending cap can hold it and the queue will skip it. Pick another engine, or run it from the title.`
  const cap = monthlyCap > 0
    ? `It stops at your $${monthlyCap.toFixed(2)} monthly spending cap.`
    : 'No monthly spending cap is set, so the queue will skip it: set one in Settings > Spending.'
  return `Uses ${engineLabel}, which costs money. ${cap}`
}

const STEP_STAGE: Record<QueueStep, StageId> = { transcribe: 'source', translate: 'translate', export: 'export' }

/** The title stage where a step's options are changed. */
export const settingsStage = (step: QueueStep): { stage: StageId; label: string } => ({
  stage: STEP_STAGE[step],
  label: STAGE_LABELS[STEP_STAGE[step]],
})

/** A saved-settings row's value; the engine row names the engine in words. */
export function savedSettingValue(row: QueueSettingRow): string {
  if (!row.engine) return row.value
  const engine = humanize('engine', row.engine)
  return row.value ? `${engine}, ${row.value}` : engine
}

/** The edits that differ from the title's saved values: only these are sent, so the rest keep following the title. */
export function changedEdits(fields: QueueSettingField[], edits: QueueSettingEdits): QueueSettingEdits | undefined {
  const out: QueueSettingEdits = {}
  for (const f of fields) {
    if (f.key in edits && edits[f.key] !== f.value && !f.locked) out[f.key] = edits[f.key]
  }
  return Object.keys(out).length ? out : undefined
}
