// The Watch page's open "better wording" box. It holds the card on its line, as a fix does, so the sound moving on
// doesn't drop what is typed.
import { useState, type Dispatch, type SetStateAction } from 'react'

import type { ReviewLine } from '../../types/review'

export function useSuggestion(lines: ReviewLine[], setLines: Dispatch<SetStateAction<ReviewLine[] | null>>, say: (text: string) => void) {
  const [draft, setDraft] = useState<{ lineId: number; text: string } | null>(null)
  // The box is offered only on a line marked wrong, so a line whose mark was cleared no longer holds the card.
  const suggestLine = draft ? lines.find((l) => l.id === draft.lineId && l.mark === 'wrong') ?? null : null
  const boxFor = (line: ReviewLine) => ({
    text: draft?.lineId === line.id ? draft.text : null,
    onText: (text: string | null) => setDraft(text === null ? null : { lineId: line.id, text }),
    onChanged: (rows: ReviewLine[]) => setLines(rows),
    onSaved: (saved: ReviewLine) => {
      setLines((ls) => ls?.map((l) => (l.id === saved.id ? saved : l)) ?? ls)
      // Said by the card, which may be on another line by now.
      say('Thanks. Your wording is kept for the learned style.')
    },
  })
  return { suggestLine, boxFor }
}
