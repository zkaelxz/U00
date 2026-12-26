import { readFileSync } from 'node:fs'

import { act, createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { installFakeDom, propsOf, type FakeElement } from '../../testDom'
import type { LineNoteCreate, ReviewLine, ReviewNote } from '../../types/review'
import { NotesCard } from './NotesCard'

const { doc } = installFakeDom()
const { createRoot } = await import('react-dom/client')
afterAll(() => vi.unstubAllGlobals())

const api = vi.hoisted(() => ({ addNote: vi.fn(), deleteNote: vi.fn() }))
vi.mock('../../api/review', async (orig) => ({ ...(await orig<typeof import('../../api/review')>()), ...api }))

const line = { id: 7, idx: 3 } as ReviewLine
const nextLine = { id: 8, idx: 4 } as ReviewLine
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

const NOTE_TYPES = [...readFileSync(new URL('../../../../translate/translation_notes.py', import.meta.url), 'utf8')
  .split('NOTE_TYPES = {')[1].split('}')[0].matchAll(/"(\w+)":/g)].map((m) => m[1])

describe('NotesCard saving', () => {
  // The rows as the server keeps them (lines_service.add_note, db.save_translation_notes): one per line and term,
  // so saving a term the line already has rewrites that row and answers with its id.
  let rows: ReviewNote[]
  let nextId: number
  let container: FakeElement
  let root: ReturnType<typeof createRoot>
  let shownLine: ReviewLine

  const render = () => root.render(createElement(NotesCard, {
    dramaId: 1, line: shownLine, canEdit: true, notes: { ...notes, notes: rows.map((r) => ({ ...r })), reload: render },
  }))
  const button = (label: string) => container.find((e) => e.tagName === 'BUTTON' && e.textContent === label)
  const field = (label: string) => container.find((e) => e.getAttribute('aria-label') === label)
  const press = (label: string) => act(async () => propsOf(button(label)).onClick())
  const type = (label: string, value: string) => act(async () => propsOf(field(label)).onChange({ target: { value } }))
  const showLine = (l: ReviewLine) => act(async () => {
    shownLine = l
    render()
  })
  const saved = () => rows.map((r) => [r.line_id, r.term, r.note])

  beforeEach(async () => {
    rows = [{ ...note }, { ...other }]
    nextId = 3
    api.addNote.mockReset().mockImplementation(async (_drama: number, n: LineNoteCreate) => {
      if (!n.term || !n.note || !NOTE_TYPES.includes(n.note_type)) throw new Error('422')
      const same = rows.find((r) => r.line_id === n.line_id && r.term === n.term)
      if (same) return Object.assign(same, { note_type: n.note_type, note: n.note })
      const row = { ...n, id: nextId++, drama_id: 1, line_idx: 0, created_at: null }
      rows.push(row)
      return row
    })
    api.deleteNote.mockReset().mockImplementation(async (_drama: number, id: number) => {
      rows = rows.filter((r) => r.id !== id)
      return { deleted: true, note_id: id }
    })
    container = doc.body.appendChild(doc.createElement('div')) as FakeElement
    root = createRoot(container as unknown as Element)
    await showLine(line)
  })
  afterEach(() => act(async () => root.unmount()))

  it('keeps a note whose wording was changed', async () => {
    await press('Edit')
    await type('Note text', 'a pun on the name')
    await press('Save note')
    expect(saved()).toEqual([[7, 'Qijutang', 'a pun on the name'], [8, 'Elsewhere', 'a pun']])
    expect(button('Add note')).not.toBeNull()
  })

  it('keeps the type of a note it changes, for every type the server takes', async () => {
    expect(NOTE_TYPES).toContain('wordplay')
    for (const note_type of NOTE_TYPES) {
      rows = [{ ...note, note_type }]
      await showLine(line)
      await press('Edit')
      await type('Note text', `reworded ${note_type}`)
      await press('Save note')
      expect(rows).toEqual([{ ...note, note_type, note: `reworded ${note_type}` }])
    }
  })

  it('can change a reflect run\'s critique, which has no term and a type the server refuses', async () => {
    rows = [{ ...note, term: '', note_type: 'reflection' }]
    await showLine(line)
    await press('Edit')
    await type('Note term', 'Qijutang')
    await press('Save note')
    expect(saved()).toEqual([[7, 'Qijutang', 'a pun']])
  })

  it('leaves one note after its term was changed', async () => {
    await press('Edit')
    await type('Note term', 'Qiju Hall')
    await press('Save note')
    expect(saved()).toEqual([[8, 'Elsewhere', 'a pun'], [7, 'Qiju Hall', 'a pun']])
  })

  it('adds a note, with a type the server takes', async () => {
    await type('Note term', 'zhiji')
    await type('Note text', 'a soulmate')
    await press('Add note')
    expect(saved()).toContainEqual([7, 'zhiji', 'a soulmate'])
    expect(container.find((e) => e.getAttribute('role') === 'alert')).toBeNull()
  })

  it('waits for the term, which the server needs', async () => {
    await type('Note text', 'a soulmate')
    expect(propsOf(button('Add note')).disabled).toBe(true)
    await type('Note term', 'zhiji')
    expect(propsOf(button('Add note')).disabled).toBe(false)
  })

  it('saves a change to the note\'s own line when the video has moved on', async () => {
    await press('Edit')
    await showLine(nextLine)
    await type('Note text', 'reworded')
    await press('Save note')
    expect(saved()).toEqual([[7, 'Qijutang', 'reworded'], [8, 'Elsewhere', 'a pun']])
  })

  it('does not write over another note of the line that has the same term', async () => {
    rows.push({ ...note, id: 5, term: 'zhiji', note: 'a soulmate' })
    await showLine(line)
    await press('Edit')
    await type('Note term', 'zhiji')
    await press('Save note')
    expect(saved()).toEqual([[7, 'Qijutang', 'a pun'], [8, 'Elsewhere', 'a pun'], [7, 'zhiji', 'a soulmate']])
    expect(container.find((e) => e.getAttribute('role') === 'alert')?.textContent).toContain('zhiji')
  })
})
