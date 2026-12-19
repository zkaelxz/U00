// One-tap speakers for a line that has none; nothing is set until one is pressed.
import { buttonClass } from '../../../../components/uiClasses'
import { lineNumber } from '../../../../lineNumber'
import type { ReviewLine, SpeakerGuess } from '../../../../types/review'
import type { RowActions } from './LineRow'
import { needsSpeaker } from './reviewLogic'
import { guessReason, type Reason } from './speakerGuessReason'

// Short enough for a phone's chip; the reason in words is in the button's name, which starts with the visible speaker
// so voice control finds the button by what it shows.
const MARK: Record<Reason, string> = { above: '↑', below: '↓', voice: 'voice' }

interface Props {
  guesses: SpeakerGuess[]
  lineNumber: number
  // Desktop, active row: shows the 1/2/3 keys that pick a guess.
  showKeys: boolean
  // Roving Tab order: only the active row's buttons take Tab.
  tabbable: boolean
  onAccept: (speaker: string) => void
}

const lowerFirst = (s: string) => s.charAt(0).toLowerCase() + s.slice(1)

export function SpeakerGuesses({ guesses, lineNumber, showKeys, tabbable, onAccept }: Props) {
  return (
    <div className="review-speaker-guess" role="group" aria-label={`Suggested speaker for line ${lineNumber}`} data-testid="speaker-guess">
      <span className="muted">Speaker?</span>
      {guesses.map((g, i) => (
        <button
          key={g.speaker}
          type="button"
          className={buttonClass('secondary', 'sm')}
          tabIndex={tabbable ? undefined : -1}
          onClick={() => onAccept(g.speaker)}
        >
          {showKeys && <kbd aria-hidden="true">{i + 1}</kbd>}
          {/* The whole name in one hidden span: split across the flex row's spans it read as "Cray , same as". */}
          <span aria-hidden="true">{g.speaker}</span>
          <span className="review-speaker-guess-why" aria-hidden="true">{g.reasons.map((r) => MARK[r]).join(' ')}</span>
          <span className="sr-only">{g.speaker}, {lowerFirst(guessReason(g.reasons))}</span>
        </button>
      ))}
    </div>
  )
}

// A line row's guesses: shown only while the line still needs a speaker, so a taken one disappears at once.
export function RowSpeakerGuesses({ line, guesses, active, isPhone, actions }: {
  line: ReviewLine
  guesses?: SpeakerGuess[] | null
  active: boolean
  isPhone: boolean
  actions: RowActions
}) {
  if (!guesses?.length || !needsSpeaker(line)) return null
  return (
    <SpeakerGuesses guesses={guesses} lineNumber={lineNumber(line.idx)} showKeys={active && !isPhone} tabbable={active}
      onAccept={(speaker) => void actions.acceptSpeaker(line.id, speaker)} />
  )
}
