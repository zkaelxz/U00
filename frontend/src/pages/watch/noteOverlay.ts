// What the Watch player's notes overlay shows: the translator's notes for the line being spoken, grouped per line.
import { useEffect, useState } from 'react'

import { listNotes } from '../../api/review'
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

/** The title's notes. The review area's right gates them, so someone without it (or a failed read) gets none and no overlay. */
export function useTitleNotes(id: number, reloadKey: number): ReviewNote[] {
  const [notes, setNotes] = useState<ReviewNote[]>([])
  useEffect(() => {
    let cancelled = false
    listNotes(id).then((rows) => !cancelled && setNotes(rows), () => !cancelled && setNotes([]))
    return () => {
      cancelled = true
    }
  }, [id, reloadKey])
  return notes
}
