import { copyText } from '../../../../components/clipboard'
import { compareSelectedProblem } from './compareTranscriptionLogic'
import { retimeSelectedProblem } from './retimeLogic'
import { retranscribeLinesProblem } from './retranscribeLinesLogic'
import { formatLineNumbers } from './useLineSelection'

export interface SelectionActionContext {
  dramaId: number
  selectedIds: number[]
  // Numbers shown on the rows (`#12`), ascending; lines never shown are left out.
  lineNumbers: number[]
  clear: () => void
  // A short message in the Review status line.
  notify: (message: string) => void
  // Opens Review's Compare transcription section on the ticked lines.
  openCompare: () => void
  // Opens Review's Re-time with Qwen3 aligner section on the ticked lines.
  openRetime: () => void
  // Opens the Set speaker panel on the ticked lines.
  openSetSpeaker: () => void
  // Opens Review's Re-transcribe section and starts it on exactly these lines.
  openRetranscribe: (lineIds: number[]) => void
  // Why Re-align words can't run on this many lines (no audio, a missing package), or null.
  realignWordsProblem: (count: number) => string | null
  // Starts the job that re-hears these lines and stores only their word timings; true once it started.
  realignWords: (lineIds: number[]) => Promise<boolean>
}

type SelectionState = Pick<SelectionActionContext, 'selectedIds' | 'clear'> & { lineNumbers: (ids: number[]) => number[] }
type SelectionOpeners = Pick<SelectionActionContext, 'openCompare' | 'openRetime' | 'openSetSpeaker' | 'openRetranscribe' | 'realignWordsProblem' | 'realignWords'>

// Builds the context the selection bar's actions run with, so the panel that owns the selection doesn't spell out every field.
export function selectionContext(dramaId: number, selection: SelectionState, notify: (message: string) => void, open: SelectionOpeners): SelectionActionContext {
  return { dramaId, selectedIds: selection.selectedIds, lineNumbers: selection.lineNumbers(selection.selectedIds), clear: selection.clear, notify, ...open }
}

interface SelectionAction {
  id: string
  label: string
  // A plain-words reason the action can't run on this selection; the bar then
  // disables the button and shows it.
  unavailable?: (ctx: SelectionActionContext) => string | null
  run: (ctx: SelectionActionContext) => void | Promise<void>
}

// The buttons of the selection bar, in order. Another feature adds its action
// by appending an entry here; neither the rows nor the bar change.
export const SELECTION_ACTIONS: SelectionAction[] = [
  {
    id: 'copy-line-numbers',
    label: 'Copy line numbers',
    run: async ({ lineNumbers, notify }) => {
      notify(
        (await copyText(formatLineNumbers(lineNumbers)))
          ? `Copied ${lineNumbers.length} line number${lineNumbers.length === 1 ? '' : 's'}.`
          : 'Could not copy to the clipboard.',
      )
    },
  },
  {
    id: 'compare-transcription',
    label: 'Compare transcription…',
    unavailable: ({ selectedIds }) => compareSelectedProblem(selectedIds.length),
    run: ({ openCompare }) => openCompare(),
  },
  {
    id: 're-time',
    label: 'Re-time with Qwen3 aligner…',
    unavailable: ({ selectedIds }) => retimeSelectedProblem(selectedIds.length),
    run: ({ openRetime }) => openRetime(),
  },
  {
    id: 'set-speaker',
    label: 'Set speaker…',
    run: ({ openSetSpeaker }) => openSetSpeaker(),
  },
  {
    id: 're-transcribe',
    label: 'Re-transcribe selected',
    unavailable: ({ selectedIds }) => retranscribeLinesProblem(selectedIds.length),
    run: ({ selectedIds, openRetranscribe }) => openRetranscribe(selectedIds),
  },
  {
    id: 're-align-words',
    label: 'Re-align words',
    unavailable: ({ selectedIds, realignWordsProblem }) => realignWordsProblem(selectedIds.length),
    run: async ({ selectedIds, realignWords, clear }) => {
      if (await realignWords(selectedIds)) clear()
    },
  },
]
