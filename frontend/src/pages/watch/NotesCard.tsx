// The Watch page's translator's-notes card: show or hide the overlay, and add, change or remove the current line's notes.
import { useState } from 'react'

import { addNote, deleteNote } from '../../api/review'
import { buttonClass } from '../../components/uiClasses'
import type { ReviewLine, ReviewNote } from '../../types/review'
import type { useWatchNotes } from './noteOverlay'

type Notes = ReturnType<typeof useWatchNotes>

// The types the server takes (NOTE_TYPES in translate/translation_notes.py). A reflect run's critique is listed here
// too, with a type of its own that the server refuses.
const NOTE_TYPES = ['idiom', 'wordplay', 'name_meaning', 'allusion', 'cultural', 'honorific']

export function NotesCard({ dramaId, line, notes, canEdit }: { dramaId: number; line: ReviewLine | null; notes: Notes; canEdit: boolean }) {
  const [term, setTerm] = useState('')
  const [text, setText] = useState('')
  // The note being changed, with the line it was opened on: the current line moves on while the video plays.
  const [editing, setEditing] = useState<ReviewNote | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const mine = line ? notes.notes.filter((n) => (n.line_id != null ? n.line_id === line.id : n.line_idx === line.idx)) : []

  const run = async (job: () => Promise<unknown>) => {
    setBusy(true)
    setError('')
    try {
      await job()
      notes.reload()
      return true
    } catch {
      setError('That did not save. Try again.')
      return false
    } finally {
      setBusy(false)
    }
  }
  const clear = () => {
    setEditing(null)
    setTerm('')
    setText('')
    setError('')
  }
  const save = async () => {
    const lineId = editing?.line_id ?? line?.id
    const word = term.trim()
    if (lineId == null || !word || !text.trim()) return
    // The server keeps one note per line and term, so saving a term another note has would write over that note.
    if (notes.notes.some((n) => n.id !== editing?.id && n.line_id === lineId && n.term === word)) {
      setError(`This line already has a note for "${word}". Change that one instead.`)
      return
    }
    const noteType = NOTE_TYPES.find((t) => t === editing?.note_type) ?? 'cultural'
    const ok = await run(async () => {
      const saved = await addNote(dramaId, { line_id: lineId, term: word, note_type: noteType, note: text.trim() })
      // With the term unchanged the server rewrites this same note, so only a different id leaves an old one to remove.
      if (editing && saved.id !== editing.id) await deleteNote(dramaId, editing.id)
    })
    if (ok) clear()
  }

  return (
    <section className="card watch-notes" aria-label="Translator's notes">
      <label className="watch-notes-toggle">
        <input type="checkbox" checked={notes.shown} onChange={(e) => notes.setShown(e.target.checked)} /> Show translator's notes on the video
      </label>
      {canEdit && line && (
        <>
          {mine.length === 0 && <p className="watch-notes-empty">No note on this line.</p>}
          <ul className="watch-notes-list">
            {mine.map((n) => (
              <li key={n.id}>
                <span>{[n.term, n.note].filter(Boolean).join(': ')}</span>
                <button type="button" className={buttonClass('ghost', 'sm')} disabled={busy} onClick={() => { setEditing({ ...n, line_id: line.id }); setTerm(n.term ?? ''); setText(n.note ?? '') }}>Edit</button>
                <button type="button" className={buttonClass('danger', 'sm')} disabled={busy} onClick={() => void run(() => deleteNote(dramaId, n.id))}>Delete</button>
              </li>
            ))}
          </ul>
          <input aria-label="Note term" placeholder="Term" value={term} onChange={(e) => setTerm(e.target.value)} />
          <textarea aria-label="Note text" placeholder={editing ? 'Change the note' : 'Add a note to this line'} value={text} onChange={(e) => setText(e.target.value)} rows={2} />
          <div className="watch-card-actions">
            <button type="button" className={buttonClass('primary', 'sm')} disabled={busy || !term.trim() || !text.trim()} onClick={() => void save()}>{editing ? 'Save note' : 'Add note'}</button>
            {editing && <button type="button" className={buttonClass('ghost', 'sm')} onClick={clear}>Cancel</button>}
          </div>
          {error && <p role="alert">{error}</p>}
        </>
      )}
    </section>
  )
}
