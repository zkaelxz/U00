// What is typed on the Watch page while the sound plays on: a note goes to the line it was started on, and a wording
// suggestion stays open on its own line.
import { afterEach, expect, it, vi } from 'vitest'

import { installFakeDom, propsOf, type FakeElement } from '../../testDom'
import type { LineNoteCreate, ReviewLine, ReviewNote } from '../../types/review'

const { doc } = installFakeDom()
const api = vi.hoisted(() => ({
  // As the server answers: a term the line already has rewrites that note (77) and keeps its id.
  addNote: vi.fn(async (_id: number, n: LineNoteCreate) => ({ ...n, id: n.line_id === 5 && n.term === 't' ? 77 : 78 })),
  deleteNote: vi.fn(async () => undefined),
  sendLineFeedback: vi.fn(async () => ({ id: 5, en: 'Five', mark: 'wrong' })),
  listAllLines: vi.fn(async () => [] as ReviewLine[]),
}))
vi.mock('../../api/review', async (orig) => ({ ...(await orig<typeof import('../../api/review')>()), ...api }))

const { act, createElement, useState } = await import('react')
const { createRoot } = await import('react-dom/client')
const { NotesCard } = await import('./NotesCard')
const { LineFeedback } = await import('./LineFeedback')
const { useSuggestion } = await import('./useSuggestion')

const line = (id: number, en: string) => ({ id, idx: id - 1, en, mark: 'wrong' }) as ReviewLine
const five = line(5, 'Five')
const six = line(6, 'Six')
const note = { id: 77, line_id: 5, line_idx: 4, term: 't', note: 'old', note_type: 'wordplay' } as ReviewNote
const notes = { notes: [note], reload: vi.fn(), shown: true, setShown: vi.fn(), text: '' }

const mount = () => {
  const box = doc.body.appendChild(doc.createElement('div')) as FakeElement
  const root = createRoot(box as unknown as Element)
  const button = (text: string) => box.find((e) => e.tagName === 'BUTTON' && e.textContent === text)
  return {
    box,
    show: (el: Parameters<typeof root.render>[0]) => act(async () => root.render(el)),
    has: (text: string) => button(text) !== null,
    press: (text: string) => act(async () => { propsOf(button(text)!).onClick() }),
    type: (text: string) => act(async () => {
      propsOf(box.find((e) => e.tagName === 'TEXTAREA')!).onChange({ target: { value: text } } as never)
    }),
    term: (text: string) => act(async () => {
      propsOf(box.find((e) => e.getAttribute('aria-label') === 'Note term')!).onChange({ target: { value: text } } as never)
    }),
  }
}
const notesOn = (at: ReviewLine | null) => createElement(NotesCard, { dramaId: 1, line: at, notes, canEdit: true })

afterEach(() => vi.clearAllMocks())

it('saves an edited note on its own line after the sound has moved on', async () => {
  const page = mount()
  await page.show(notesOn(five))
  await page.press('Edit')
  await page.type('new')
  await page.show(notesOn(six))
  expect(page.box.textContent).toContain('Your note is for the line “Five”.')
  await page.press('Save note')
  expect(api.addNote).toHaveBeenCalledWith(1, { line_id: 5, term: 't', note_type: 'wordplay', note: 'new' })
  expect(api.deleteNote).not.toHaveBeenCalled()
})

it('saves a new note on the line the typing started on, and the next one on the line playing then', async () => {
  const page = mount()
  await page.show(notesOn(five))
  await page.type('first')
  await page.term('one')
  await page.show(notesOn(null))
  await page.show(notesOn(six))
  await page.press('Add note')
  expect(api.addNote).toHaveBeenLastCalledWith(1, expect.objectContaining({ line_id: 5, note: 'first' }))
  await page.type('second')
  await page.term('two')
  await page.press('Add note')
  expect(api.addNote).toHaveBeenLastCalledWith(1, expect.objectContaining({ line_id: 6, note: 'second' }))
})

it('forgets the line when the text is emptied again', async () => {
  const page = mount()
  await page.show(notesOn(five))
  await page.type('x')
  await page.type('')
  await page.show(notesOn(six))
  await page.type('y')
  await page.term('word')
  await page.press('Add note')
  expect(api.addNote).toHaveBeenLastCalledWith(1, expect.objectContaining({ line_id: 6 }))
})

it('keeps a wording suggestion open on its line until it is sent or cancelled', async () => {
  const say = vi.fn()
  function Card({ current }: { current: ReviewLine }) {
    const { suggestLine, boxFor } = useSuggestion([five, six], vi.fn(), say)
    const shown = suggestLine ?? current
    return createElement('div', null, `on ${shown.en}`, createElement(LineFeedback, { key: shown.id, id: 1, line: shown, ...boxFor(shown) }))
  }
  const page = mount()
  await page.show(createElement(Card, { current: five }))
  await page.press('Suggest better wording')
  await page.type('better')
  await page.show(createElement(Card, { current: six }))
  expect(page.box.textContent).toContain('on Five')
  await page.press('Send')
  expect(api.sendLineFeedback).toHaveBeenCalledWith(1, 5, 'better', 'Five')
  expect(say).toHaveBeenCalledWith('Thanks. Your wording is kept for the learned style.')
  expect(page.box.textContent).toContain('on Six')
  await page.press('Suggest better wording')
  await page.press('Cancel')
  expect(page.has('Suggest better wording')).toBe(true)
})

it('reads the lines again when the suggested line had changed, so the next Send is taken', async () => {
  const { ApiError } = await import('../../api/client')
  api.sendLineFeedback.mockRejectedValueOnce(new ApiError(409, { code: 'conflict', message: 'changed' }))
  api.listAllLines.mockResolvedValueOnce([line(5, 'Fifth'), six])
  function Card() {
    const [lines, setLines] = useState<ReviewLine[] | null>([five, six])
    const { boxFor } = useSuggestion(lines ?? [], setLines, vi.fn())
    const shown = (lines ?? [])[0]
    return createElement('div', null, `on ${shown.en}`, createElement(LineFeedback, { id: 1, line: shown, ...boxFor(shown) }))
  }
  const page = mount()
  await page.show(createElement(Card))
  await page.press('Suggest better wording')
  await page.type('better')
  await page.press('Send')
  expect(page.box.textContent).toContain('This line changed.')
  expect(page.box.textContent).toContain('on Fifth')
  await page.press('Send')
  expect(api.sendLineFeedback).toHaveBeenLastCalledWith(1, 5, 'better', 'Fifth')
})
