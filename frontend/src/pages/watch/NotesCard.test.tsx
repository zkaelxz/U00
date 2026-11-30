import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import type { ReviewLine, ReviewNote } from '../../types/review'
import { NotesCard } from './NotesCard'

const line = { id: 7, idx: 3 } as ReviewLine
const note = { id: 1, drama_id: 1, line_id: 7, line_idx: 3, term: 'Qijutang', note_type: 'wordplay', note: 'a pun' } as ReviewNote
const other = { ...note, id: 2, line_id: 8, line_idx: 4, term: 'Elsewhere' } as ReviewNote
const notes = { notes: [note, other], reload: vi.fn(), shown: true, setShown: vi.fn(), text: '' }
const html = (canEdit: boolean) => renderToStaticMarkup(<NotesCard dramaId={1} line={line} notes={notes} canEdit={canEdit} />)

describe('NotesCard', () => {
  it('lets anyone hide the overlay but only an editor change notes', () => {
    expect(html(false)).toContain('Show translator')
    expect(html(false)).not.toContain('Add note')
    expect(html(true)).toContain('Add note')
  })
  it('lists only the current line\'s notes with edit and delete', () => {
    const out = html(true)
    expect(out).toContain('Qijutang: a pun')
    expect(out).not.toContain('Elsewhere')
    expect(out).toContain('Delete')
    expect(out).toContain('Edit')
  })
})
