import { useEffect, useLayoutEffect, useRef, useState } from 'react'

import { ErrorBanner } from '../../../../components/ErrorBanner'
import { KeyHint } from '../../../../components/KeyHint'
import { MenuGroup, MenuItem, MenuSeparator, PopoverMenu } from '../../../../components/PopoverMenu'
import { Sheet } from '../../../../components/Sheet'
import { useMediaQuery } from '../../../../hooks/useMediaQuery'
import { usePcOnly } from '../../../../hooks/usePcOnly'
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

// 'cases' holds the Benchmark Lab buttons, which keep a confirm step and a note of their own that a menu row can't.
export type SheetView = 'menu' | 'split' | 'merge' | 'add' | 'language' | 'cases'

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

// Room beside the row for the line menu to drop under its ⋯ without covering the row's own text;
// narrower, the actions open as a sheet over the row.
export const MENU_WIDE = '(min-width: 1280px)'
const DELETE_TIMEOUT_MS = 5000

// Two-step delete: "Delete line…" turns into "Confirm delete #n" for five
// seconds. Keyed by the sheet's line/view, so it starts fresh each time. One element for both steps, so focus
// stays on it when the confirm times out.
function DeleteButton({ idx, initialArmed, busy, blocked, menu, onDelete }: {
  idx: number
  initialArmed: boolean
  busy: boolean
  blocked: boolean
  // A menu row: focusable while off, like the menu's other rows.
  menu?: boolean
  onDelete: () => void
}) {
  const [armed, setArmed] = useState(initialArmed)
  const ref = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (!armed) return
    ref.current?.focus()
    const t = setTimeout(() => setArmed(false), DELETE_TIMEOUT_MS)
    return () => clearTimeout(t)
  }, [armed])
  const off = blocked || (armed && busy)
  const label = armed ? (busy ? 'Deleting…' : `Confirm delete #${idx}`) : 'Delete line…'
  const run = armed ? onDelete : () => setArmed(true)
  return menu ? (
    <button ref={ref} type="button" role="menuitem" tabIndex={-1} className="popmenu-item popmenu-danger" data-label={label}
            aria-disabled={off || undefined} aria-keyshortcuts="Shift+Delete" onClick={off ? undefined : run}>
      <span className="popmenu-label">{label}</span>
      <KeyHint keys="Shift+Delete" />
    </button>
  ) : (
    <button ref={ref} type="button" className="sheet-danger" disabled={off} aria-keyshortcuts="Shift+Delete" onClick={run}>
      {label}
      <KeyHint keys="Shift+Delete" />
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

type GroupName = 'Listen' | 'Fix' | 'Structure' | 'Mark' | 'Advanced'

interface LineAction {
  id: string
  label: string
  // Its key, as shown in the ? list; drawn on fine pointers and set as aria-keyshortcuts.
  keys?: string
  disabled?: boolean
  reason?: string | null
  // The sheet's rows are toggle buttons for a mark; the menu says it in the label instead.
  pressed?: boolean
  onSelect: () => void
}

// Every line action but Delete, in the desktop menu's groups. The sheet lists the same actions in another order.
function lineActionGroups(p: Props, line: ReviewLine, blocked: string | null, cases: boolean): [GroupName, LineAction[]][] {
  const a = p.actions
  const retranscribe = retranscribeMenuState(p.canRetranscribe, blocked, p.retranscribeNeed?.reason ?? null)
  const allLinesOnly = p.limited && !blocked ? 'Only in the All lines view.' : null
  const needsEnglish = line.en ? null : 'Needs a translation first.'
  const listen: LineAction[] = p.hasMedia ? [{ id: 'play', label: '▶ Play line', keys: 'Space', onSelect: a.onPlay }] : []
  const fix: LineAction[] = [
    { id: 'details', label: 'Edit details', keys: 'D', onSelect: a.onEditDetails },
    { id: 'improve', label: 'Re-write (AI)', keys: 'I', disabled: !line.en, reason: needsEnglish, onSelect: a.onImprove },
    { id: 'why', label: 'Why this? (AI)', keys: 'W', onSelect: a.onWhy },
    { id: 'alternatives', label: 'Alternatives (AI)', disabled: !line.en || !line.zh, reason: needsEnglish, onSelect: () => a.onTool('alternatives') },
    { id: 'grammar', label: 'Grammar breakdown (AI)', disabled: !line.zh, onSelect: () => a.onTool('grammar') },
    { id: 'retranscribe', label: 'Re-transcribe…', disabled: retranscribe.disabled, reason: retranscribe.reason, onSelect: a.onRetranscribe },
  ]
  if (p.timingSnap && a.onSnapToSpeech) {
    fix.push({
      id: 'snap', label: 'Snap to speech', onSelect: a.onSnapToSpeech,
      reason: `Set ${formatTime(p.timingSnap.new_start)} – ${formatTime(p.timingSnap.new_end)}; saves a history snapshot first`,
    })
  }
  fix.push({ id: 'note', label: 'Add note', onSelect: a.onAddNote })
  // A "Split here" at a chosen word belongs right after Split line…, once lines carry word timings.
  const structure: LineAction[] = [
    { id: 'split', label: 'Split line…', keys: 'Alt+Enter', disabled: !!blocked, reason: blocked, onSelect: () => a.onView('split') },
    { id: 'merge', label: 'Merge with next…', keys: 'M', disabled: !!blocked || p.limited, reason: blocked ?? allLinesOnly, onSelect: () => a.onView('merge') },
    { id: 'add', label: 'Add line after…', keys: 'A', disabled: !!blocked || p.limited, reason: blocked ?? allLinesOnly, onSelect: () => a.onView('add') },
  ]
  const mark: LineAction[] = []
  if (line.en) {
    mark.push({ id: 'checked', label: line.reviewed ? 'Mark unchecked' : 'Mark checked', keys: 'R', onSelect: () => a.onSetReviewed(!line.reviewed) })
    for (const m of ['wrong', 'mixed'] as const) {
      mark.push({ id: m, label: line.mark === m ? `Clear the ${m} mark` : `Mark ${m}`, pressed: line.mark === m, onSelect: () => a.onSetMark(line.mark === m ? null : m) })
    }
  }
  if (line.flag) mark.push({ id: 'dismiss', label: isSourceChanged(line) ? 'Keep English' : 'Dismiss flag', keys: 'F', onSelect: a.onDismissFlag })
  const advanced: LineAction[] = [{ id: 'language', label: 'Set language…', onSelect: () => a.onView('language') }]
  if (cases) advanced.push({ id: 'cases', label: 'Benchmark Lab cases…', onSelect: () => a.onView('cases') })
  return [['Listen', listen], ['Fix', fix], ['Structure', structure], ['Mark', mark], ['Advanced', advanced]]
}

// A phone's thumb reaches the top of the sheet first: the verdicts and Play lead, the rest follow in the menu's order.
const SHEET_FIRST = ['checked', 'wrong', 'play']

function sheetOrder(groups: [GroupName, LineAction[]][]): LineAction[] {
  const all = groups.flatMap(([, items]) => items)
  const first = SHEET_FIRST.flatMap((id) => all.filter((x) => x.id === id))
  return [...first, ...all.filter((x) => !SHEET_FIRST.includes(x.id))]
}

function SheetRow({ item }: { item: LineAction }) {
  return (
    <li>
      <button type="button" disabled={item.disabled} aria-pressed={item.pressed} aria-keyshortcuts={item.keys} onClick={item.onSelect}>
        {item.label}
        {item.keys && <KeyHint keys={item.keys} />}
        {item.reason && <span className="sheet-reason">{item.reason}</span>}
      </button>
    </li>
  )
}

// The open line's ⋯ button, looked up after the commit that opened the menu, not while rendering it: opening the
// menu from a row that wasn't active redraws that row in the same commit, and its ⋯ moves from the meta line to the
// toolbar. undefined until looked up, null when it isn't there.
function useMoreButton(lineId: number | null): HTMLElement | null | undefined {
  const [el, setEl] = useState<HTMLElement | null | undefined>(undefined)
  useLayoutEffect(() => {
    if (lineId === null) {
      if (el !== undefined) setEl(undefined)
      return
    }
    if (el?.isConnected && el.closest(`[data-line-id="${lineId}"]`)) return
    const found = document.querySelector<HTMLElement>(`[data-line-id="${lineId}"] [data-line-more]`)
    if (found !== el) setEl(found)
  }, [lineId, el])
  return el
}

// The line's ⋯: a sheet of 48px rows on phones and mid-size screens, a menu under the button on wide ones. The split,
// merge, add, language and Benchmark Lab forms always open in the sheet. Deleting is two-step and always last.
export function LineActionsSheet(p: Props) {
  const { state, line } = p
  const pc = usePcOnly()
  const key = state ? `${state.lineId}-${state.view}-${state.armDelete ? 1 : 0}` : ''
  const blocked = p.jobRunning ? JOB_RUNNING_MESSAGE : null
  const view = state?.view ?? 'menu'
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
            : view === 'cases'
              ? `Benchmark Lab cases from #${lineNumber(line.idx)}`
              : `Line #${lineNumber(line.idx)}`
  const next = line ? p.run[1] ?? null : null
  const back = () => p.actions.onView('menu')
  const canCases = p.dramaId !== undefined && pc !== 'remote'
  // The line left the view while its sheet was opening (saving the draft on the way to ⋯ can clear its flag
  // under Flagged): close rather than fall through to the Add first line form, which is for a title with no lines.
  const gone = !!state && state.lineId !== null && !line
  const close = p.actions.onClose
  useEffect(() => {
    if (gone) close()
  }, [gone, close])
  const anchored = useMediaQuery(MENU_WIDE)
  const wantMenu = !!(anchored && state && line && view === 'menu')
  const anchor = useMoreButton(wantMenu && line ? line.id : null)
  // Neither is drawn for the moment the button is being looked up; a row with no ⋯ gets the sheet.
  const asMenu = wantMenu && anchor !== null
  const notice = p.errorText
    ? <p className="error" role="alert" data-testid="structure-error">{p.errorText}</p>
    : <ErrorBanner error={p.error} />
  const deleteButton = (menu: boolean) => line && state && (
    <DeleteButton key={key} idx={lineNumber(line.idx)} initialArmed={!!state.armDelete} busy={p.busy} blocked={!!blocked} menu={menu} onDelete={p.actions.onDelete} />
  )

  return (
    <>
      {asMenu && anchor && line && (
        <PopoverMenu label={title} anchor={anchor} onClose={p.actions.onClose} notice={notice}>
          {lineActionGroups(p, line, blocked, canCases).filter(([, items]) => items.length > 0).map(([name, items]) => (
            <MenuGroup key={name} label={name}>
              {items.map((item) => (
                <MenuItem key={item.id} label={item.label} keys={item.keys} disabled={item.disabled} reason={item.reason} onSelect={item.onSelect} />
              ))}
            </MenuGroup>
          ))}
          <MenuSeparator />
          {deleteButton(true)}
        </PopoverMenu>
      )}
      <Sheet open={!!state && !asMenu && !gone} title={title} onClose={p.actions.onClose}>
        {state && !asMenu && !gone && (
          <>
            {notice}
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
            {line && view === 'cases' && p.dramaId !== undefined && (
              <>
                <ul className="sheet-menu">
                  <li><RegressionTestButton key={line.id} dramaId={p.dramaId} line={line} /></li>
                  <li><HardSubCaseButton key={line.id} dramaId={p.dramaId} line={line} /></li>
                </ul>
                <div className="actions">
                  <button type="button" className={buttonClass('ghost')} onClick={back}>Back</button>
                </div>
              </>
            )}
            {line && view === 'menu' && line.flag && (
              <p className="review-flag-full" data-testid="sheet-flag">
                <span aria-hidden="true">⚑ </span>Flagged: {queueReason(line)?.text}
              </p>
            )}
            {line && view === 'menu' && (
              <ul className="sheet-menu">
                {sheetOrder(lineActionGroups(p, line, blocked, false)).map((item) => <SheetRow key={item.id} item={item} />)}
                {p.dramaId !== undefined && (
                  <li><RegressionTestButton key={line.id} dramaId={p.dramaId} line={line} /></li>
                )}
                {p.dramaId !== undefined && (
                  <li><HardSubCaseButton key={line.id} dramaId={p.dramaId} line={line} /></li>
                )}
                <li>{deleteButton(false)}</li>
              </ul>
            )}
          </>
        )}
      </Sheet>
    </>
  )
}
