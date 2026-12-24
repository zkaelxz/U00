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
  // The note being changed. There is no edit route: saving adds the new wording, then removes this note if it is still there.
  const [editing, setEditing] = useState<ReviewNote | null>(null)
  // The line the text belongs to: where the typing started, however far the sound has moved on since.
  const [target, setTarget] = useState<ReviewLine | null>(null)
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
    setTarget(null)
    setTerm('')
    setText('')
    setError('')
  }
  const typed = (nextTerm: string, nextText: string) => {
    setTerm(nextTerm)
    setText(nextText)
    setTarget((t) => (editing || nextTerm || nextText ? t ?? line : null))
  }
  const save = async () => {
    const at = target ?? line
    const word = term.trim()
    if (!at || !word || !text.trim()) return
    // The server keeps one note per line and term, so saving a term another note has would write over that note.
    if (notes.notes.some((n) => n.id !== editing?.id && n.line_id === at.id && n.term === word)) {
      setError(`This line already has a note for "${word}". Change that one instead.`)
      return
    }
    const noteType = NOTE_TYPES.find((t) => t === editing?.note_type) ?? 'cultural'
    const ok = await run(async () => {
      const saved = await addNote(dramaId, { line_id: at.id, term: word, note_type: noteType, note: text.trim() })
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
      {canEdit && (line || target) && (
        <>
          {line && mine.length === 0 && <p className="watch-notes-empty">No note on this line.</p>}
          <ul className="watch-notes-list">
            {mine.map((n) => (
              <li key={n.id}>
                <span>{[n.term, n.note].filter(Boolean).join(': ')}</span>
                <button type="button" className={buttonClass('ghost', 'sm')} disabled={busy} onClick={() => { setEditing(n); setTarget(line); setTerm(n.term ?? ''); setText(n.note ?? '') }}>Edit</button>
                <button type="button" className={buttonClass('danger', 'sm')} disabled={busy} onClick={() => void run(() => deleteNote(dramaId, n.id))}>Delete</button>
              </li>
            ))}
          </ul>
          {target && target.id !== line?.id && (
            <p className="watch-notes-empty">Your note is for the line “{target.en || target.zh}”.</p>
          )}
          <input aria-label="Note term" placeholder="Term" value={term} onChange={(e) => typed(e.target.value, text)} />
          <textarea aria-label="Note text" placeholder={editing ? 'Change the note' : 'Add a note to this line'} value={text} onChange={(e) => typed(term, e.target.value)} rows={2} />
          <div className="watch-card-actions">
            <button type="button" className={buttonClass('primary', 'sm')} disabled={busy || !term.trim() || !text.trim()} onClick={() => void save()}>{editing ? 'Save note' : 'Add note'}</button>
            {target && <button type="button" className={buttonClass('ghost', 'sm')} onClick={clear}>Cancel</button>}
          </div>
          {error && <p role="alert">{error}</p>}
        </>
      )}
    </section>
  )
}
