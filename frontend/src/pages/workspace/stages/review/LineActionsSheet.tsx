import { useEffect, useRef, useState } from 'react'

import { ErrorBanner } from '../../../../components/ErrorBanner'
import { Sheet } from '../../../../components/Sheet'
import type { LineMark, ReviewLine } from '../../../../types/review'
import { AddLineForm, type NewLine } from './AddLineForm'
import { MergeConfirm } from './MergeConfirm'
import { HardSubCaseButton } from './HardSubCaseButton'
import { RegressionTestButton } from './RegressionTestButton'
import { Field } from '../../../../components/Field'
import { buttonClass } from '../../../../components/uiClasses'
import { languageLabel } from '../../../../labels'
import { LINE_LANGUAGES, titleDefaultLabel, type LanguageScope } from './reviewDraft'
import { JOB_RUNNING_MESSAGE } from './reviewResegment'
import { SplitDialog, type SplitChoice } from './SplitDialog'
import { lineNumber } from '../../../../lineNumber'
import { retranscribeMenuState } from './retranscribeLogic'
import { isSourceChanged } from '../sourceChanged'
import { formatTime, type ToolMode } from './reviewLogic'
import { queueReason } from './checkQueueModel'
import type { TimingSuggestion } from '../../../../types/timingCheck'

export type SheetView = 'menu' | 'split' | 'merge' | 'add' | 'language'

export interface SheetState {
  lineId: number | null
  view: SheetView
  // Shift+Delete opens the menu with delete already armed.
  armDelete?: boolean
  splitAt?: number
  splitEnAt?: number | null
  // A cut time to start from (the waveform's Split at word).
  splitTime?: number | null
}

/** What the sheet can ask the panel to do; the panel builds it once per render. */
export interface SheetActions {
  onView: (view: SheetView) => void
  onClose: () => void
  onPlay: () => void
  onPlayRange?: (start: number, end: number) => void
  onEditDetails: () => void
  onRetranscribe: () => void
  onImprove: () => void
  onWhy: () => void
  onTool: (mode: ToolMode) => void
  onDismissFlag: () => void
  onSetReviewed: (reviewed: boolean) => void
  onSetMark: (mark: LineMark | null) => void
  onSnapToSpeech?: () => void
  onAddNote: () => void
  onSplit: (choice: SplitChoice) => void
  onMerge: (ids: number[]) => void
  onAdd: (line: NewLine) => void
  onAddAndTranscribe?: (line: NewLine) => void
  onDelete: () => void
  onSetLanguage: (lang: string, scope: LanguageScope) => void
}

interface Props {
  state: SheetState | null
  // null for "Add first line" on an empty drama.
  line: ReviewLine | null
  // The line and the ones after it on this page (merge candidates).
  run: ReviewLine[]
  hasMedia: boolean
  jobRunning: boolean
  // Filtered or search view: merge and add need the true neighbour.
  limited: boolean
  busy: boolean
  error: unknown
  errorText: string | null
  canRetranscribe: boolean
  // Why Re-transcribe is off when the audio is there but an install is missing (Whisper).
  retranscribeNeed?: { reason: string } | null
  // The saved timing suggestion for this line, when the timing check found one.
  timingSnap?: TimingSuggestion | null
  sourceLanguage: string | null
  // Shows "Add as regression test" (PC only) when given.
  dramaId?: number
  actions: SheetActions
}

const DELETE_TIMEOUT_MS = 5000

// The "⋯" sheet for one line: every line action in 48px rows, and the split,
// merge and add forms. Deleting is two-step: the button turns into
// "Confirm delete #n" for five seconds.
// Two-step delete: "Delete line…" turns into "Confirm delete #n" for five
// seconds. Keyed by the sheet's line/view, so it starts fresh each time.
function DeleteButton({ idx, initialArmed, busy, blocked, onDelete }: {
  idx: number
  initialArmed: boolean
  busy: boolean
  blocked: boolean
  onDelete: () => void
}) {
  const [armed, setArmed] = useState(initialArmed)
  const confirmRef = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (!armed) return
    confirmRef.current?.focus()
    const t = setTimeout(() => setArmed(false), DELETE_TIMEOUT_MS)
    return () => clearTimeout(t)
  }, [armed])
  return armed ? (
    <button ref={confirmRef} type="button" className="sheet-danger" disabled={busy || blocked} onClick={onDelete}>
      {busy ? 'Deleting…' : `Confirm delete #${idx}`}
    </button>
  ) : (
    <button type="button" className="sheet-danger" disabled={blocked} onClick={() => setArmed(true)}>
      Delete line…
    </button>
  )
}

// The line's spoken language, for this line or every line of its speaker.
function LanguageForm({ line, sourceLanguage, busy, onApply, onCancel }: {
  line: ReviewLine
  sourceLanguage: string | null
  busy: boolean
  onApply: (lang: string, scope: LanguageScope) => void
  onCancel: () => void
}) {
  const [lang, setLang] = useState(line.lang ?? '')
  const [scope, setScope] = useState<LanguageScope>('line')
  return (
    <form
      className="review-form"
      onSubmit={(e) => {
        e.preventDefault()
        if (!busy) onApply(lang, scope)
      }}
    >
      <Field label="Spoken language">
        <select value={lang} onChange={(e) => setLang(e.target.value)}>
          <option value="">{titleDefaultLabel(sourceLanguage)}</option>
          {LINE_LANGUAGES.map((l) => (
            <option key={l} value={l}>{languageLabel(l)}</option>
          ))}
        </select>
      </Field>
      {line.speaker && (
        <fieldset className="review-lang-scope">
          <legend>Apply to</legend>
          <label>
            <input type="radio" name="lang-scope" checked={scope === 'line'} onChange={() => setScope('line')} />
            This line
          </label>
          <label>
            <input type="radio" name="lang-scope" checked={scope === 'speaker'} onChange={() => setScope('speaker')} />
            All lines by {line.speaker}
          </label>
        </fieldset>
      )}
      <div className="actions">
        <button type="submit" className={buttonClass('primary')} disabled={busy}>
          {busy ? 'Saving…' : 'Set language'}
        </button>
        <button type="button" className={buttonClass('ghost')} onClick={onCancel}>Back</button>
      </div>
    </form>
  )
}

export function LineActionsSheet(p: Props) {
  const { state, line } = p
  const key = state ? `${state.lineId}-${state.view}-${state.armDelete ? 1 : 0}` : ''
  const blocked = p.jobRunning ? JOB_RUNNING_MESSAGE : null
  const view = state?.view ?? 'menu'
  const retranscribe = retranscribeMenuState(p.canRetranscribe, blocked, p.retranscribeNeed?.reason ?? null)
  const title = !line
    ? 'Add first line'
    : view === 'split'
      ? `Split line #${lineNumber(line.idx)}`
      : view === 'merge'
        ? `Merge #${lineNumber(line.idx)} with next`
        : view === 'add'
          ? `Add a line after #${lineNumber(line.idx)}`
          : view === 'language'
            ? `Spoken language of #${lineNumber(line.idx)}`
            : `Line #${lineNumber(line.idx)}`
  const next = line ? p.run[1] ?? null : null
  const back = () => p.actions.onView('menu')

  return (
    <Sheet open={!!state} title={title} onClose={p.actions.onClose}>
      {state && (
        <>
          {p.errorText ? (
            <p className="error" role="alert" data-testid="structure-error">{p.errorText}</p>
          ) : (
            <ErrorBanner error={p.error} />
          )}
          {(!line || view === 'add') && (
            <AddLineForm
              key={line?.id ?? 'first'}
              dramaId={p.dramaId}
              after={line}
              next={next}
              busy={p.busy}
              blocked={blocked}
              onAdd={p.actions.onAdd}
              onAddAndTranscribe={p.canRetranscribe ? p.actions.onAddAndTranscribe : undefined}
              onCancel={line ? back : undefined}
            />
          )}
          {line && view === 'split' && (
            <SplitDialog
              key={`${line.id}-${state.splitAt ?? ''}-${state.splitTime ?? ''}`}
              line={line}
              initialAt={state.splitAt}
              initialEnAt={state.splitEnAt}
              initialTime={state.splitTime}
              busy={p.busy}
              blocked={blocked}
              onSplit={p.actions.onSplit}
              onPlayRange={p.hasMedia ? p.actions.onPlayRange : undefined}
              onCancel={back}
            />
          )}
          {line && view === 'merge' && (
            <MergeConfirm key={line.id} run={p.run} busy={p.busy} blocked={blocked} onMerge={p.actions.onMerge} onCancel={back} />
          )}
          {line && view === 'language' && (
            <LanguageForm
              key={line.id}
              line={line}
              sourceLanguage={p.sourceLanguage}
              busy={p.busy}
              onApply={p.actions.onSetLanguage}
              onCancel={back}
            />
          )}
          {line && view === 'menu' && line.flag && (
            <p className="review-flag-full" data-testid="sheet-flag">
              <span aria-hidden="true">⚑ </span>Flagged: {queueReason(line)?.text}
            </p>
          )}
          {line && view === 'menu' && (
            <ul className="sheet-menu">
              {p.hasMedia && (
                <li><button type="button" onClick={p.actions.onPlay}>▶ Play line</button></li>
              )}
              <li><button type="button" onClick={p.actions.onEditDetails}>Edit details</button></li>
              <li>
                <button type="button" disabled={retranscribe.disabled} onClick={p.actions.onRetranscribe}>
                  Re-transcribe…
                  {retranscribe.reason && <span className="sheet-reason">{retranscribe.reason}</span>}
                </button>
              </li>
              <li>
                <button type="button" disabled={!line.en} onClick={p.actions.onImprove}>
                  Re-write (AI)
                  {!line.en && <span className="sheet-reason">Needs a translation first.</span>}
                </button>
              </li>
              <li><button type="button" onClick={p.actions.onWhy}>Why this? (AI)</button></li>
              <li>
                <button type="button" disabled={!line.en || !line.zh} onClick={() => p.actions.onTool('alternatives')}>
                  Alternatives (AI)
                  {!line.en && <span className="sheet-reason">Needs a translation first.</span>}
                </button>
              </li>
              <li>
                <button type="button" disabled={!line.zh} onClick={() => p.actions.onTool('grammar')}>
                  Grammar breakdown (AI)
                </button>
              </li>
              <li>
                <button type="button" disabled={!!blocked} onClick={() => p.actions.onView('split')}>
                  Split line…
                  {blocked && <span className="sheet-reason">{blocked}</span>}
                </button>
              </li>
              <li>
                <button type="button" disabled={!!blocked || p.limited} onClick={() => p.actions.onView('merge')}>
                  Merge with next…
                  {p.limited && !blocked && <span className="sheet-reason">Only in the All lines view.</span>}
                </button>
              </li>
              <li>
                <button type="button" disabled={!!blocked || p.limited} onClick={() => p.actions.onView('add')}>
                  Add line after…
                  {p.limited && !blocked && <span className="sheet-reason">Only in the All lines view.</span>}
                </button>
              </li>
              <li>
                <DeleteButton
                  key={key}
                  idx={lineNumber(line.idx)}
                  initialArmed={!!state.armDelete}
                  busy={p.busy}
                  blocked={!!blocked}
                  onDelete={p.actions.onDelete}
                />
              </li>
              {p.timingSnap && p.actions.onSnapToSpeech && (
                <li>
                  <button type="button" onClick={p.actions.onSnapToSpeech}>
                    Snap to speech
                    <span className="sheet-reason">Set {formatTime(p.timingSnap.new_start)} – {formatTime(p.timingSnap.new_end)}; saves a history snapshot first</span>
                  </button>
                </li>
              )}
              {!!line.en && (
                <li><button type="button" onClick={() => p.actions.onSetReviewed(!line.reviewed)}>{line.reviewed ? 'Mark unchecked' : 'Mark checked'}</button></li>
              )}
              {!!line.en && (['wrong', 'mixed'] as const).map((m) => (
                <li key={m}><button type="button" aria-pressed={line.mark === m} onClick={() => p.actions.onSetMark(line.mark === m ? null : m)}>{line.mark === m ? `Clear the ${m} mark` : `Mark ${m}`}</button></li>
              ))}
              {line.flag && (
                <li><button type="button" onClick={p.actions.onDismissFlag}>{isSourceChanged(line) ? 'Keep English' : 'Dismiss flag'}</button></li>
              )}
              <li><button type="button" onClick={p.actions.onAddNote}>Add note</button></li>
              <li><button type="button" onClick={() => p.actions.onView('language')}>Set language…</button></li>
              {p.dramaId !== undefined && (
                <li><RegressionTestButton key={line.id} dramaId={p.dramaId} line={line} /></li>
              )}
              {p.dramaId !== undefined && (
                <li><HardSubCaseButton key={line.id} dramaId={p.dramaId} line={line} /></li>
              )}
            </ul>
          )}
        </>
      )}
    </Sheet>
  )
}
