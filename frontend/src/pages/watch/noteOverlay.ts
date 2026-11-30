// What the Watch player's notes overlay shows: the translator's notes for the line being spoken, grouped per line.
import { useCallback, useEffect, useState } from 'react'

import { listNotes } from '../../api/review'
import { usePersistedState } from '../../hooks/usePersistedState'
import type { ReviewLine, ReviewNote } from '../../types/review'

/** The notes of one line as one aside, in the form the ASS export writes ("term: note; term: note"). Empty when none. */
export function noteOverlayText(notes: readonly ReviewNote[], line: Pick<ReviewLine, 'id' | 'idx'> | null): string {
  if (!line) return ''
  // The stored line_id follows a line through merges and splits; line_idx is only the fallback for a note with no id.
  return notes
    .filter((n) => (n.line_id != null ? n.line_id === line.id : n.line_idx === line.idx))
    .map((n) => [n.term, n.note].filter((s) => s && s.trim()).join(': '))
    .filter(Boolean)
    .join('; ')
}

/** The title's notes, and a way to read them again after one is added or removed. The review area's right gates them,
 *  so someone without it (or a failed read) gets none and no overlay. */
export function useTitleNotes(id: number, reloadKey: number) {
  const [notes, setNotes] = useState<ReviewNote[]>([])
  const [again, setAgain] = useState(0)
  useEffect(() => {
    let cancelled = false
    listNotes(id).then((rows) => !cancelled && setNotes(rows), () => !cancelled && setNotes([]))
    return () => {
      cancelled = true
    }
  }, [id, reloadKey, again])
  const reload = useCallback(() => setAgain((n) => n + 1), [])
  return { notes, reload }
}

/** Everything the page needs of the notes: the overlay's text (video only, and only while shown) and the card's state. */
export function useWatchNotes(id: number, reloadKey: number, video: boolean, line: Pick<ReviewLine, 'id' | 'idx'> | null) {
  const { notes, reload } = useTitleNotes(id, reloadKey)
  const [shown, setShown] = usePersistedState('watch.notes.shown', true)
  return { notes, reload, shown, setShown, text: video && shown ? noteOverlayText(notes, line) : '' }
}
