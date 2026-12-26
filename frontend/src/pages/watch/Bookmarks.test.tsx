import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { WatchBookmark } from '../../types/reader'
import { BookmarkButton, Bookmarks } from './Bookmarks'
import { useBookmarks, type BookmarkState } from './useBookmarks'
import { withBookmark } from './bookmarkList'

const mk = (id: number, at_seconds: number, note = '') => ({ id, at_seconds, note }) as WatchBookmark

const state = (items: WatchBookmark[], deleted: WatchBookmark | null = null): BookmarkState => ({
  items, status: '', editing: null, setEditing: () => {}, deleted,
  add: async () => {}, saveNote: async () => {}, remove: async () => {}, undoDelete: () => {},
  showCard: items.length > 0 || deleted !== null,
})

// The page as Watch draws it: the button under the player, the card under both columns.
function Page({ canEdit }: { canEdit: boolean }) {
  const bookmarks = useBookmarks(1, { current: null })
  return (
    <>
      <BookmarkButton bookmarks={bookmarks} canEdit={canEdit} />
      <Bookmarks bookmarks={bookmarks} canEdit={canEdit} onPlay={() => {}} />
    </>
  )
}

describe('Bookmarks', () => {
  it('with none saved, offers the tap under the player and draws no empty card', () => {
    const html = renderToStaticMarkup(<Page canEdit />)
    expect(html).toContain('Bookmark this moment')
    expect(html).toContain('data-testid="watch-bookmark-button"')
    expect(html).not.toContain('data-testid="watch-bookmarks"')
    expect(html).not.toContain('Nothing saved yet')
  })

  it('draws nothing for someone who cannot save and has none', () => {
    expect(renderToStaticMarkup(<Page canEdit={false} />)).toBe('')
  })

  it('brings the card back with the first bookmark, and the button under the player goes', () => {
    const one = state([mk(1, 75, 'the night market')])
    const card = renderToStaticMarkup(<Bookmarks bookmarks={one} canEdit onPlay={() => {}} />)
    expect(card).toContain('data-testid="watch-bookmarks"')
    expect(card).toContain('Bookmark this moment')
    expect(card).toContain('the night market')
    expect(renderToStaticMarkup(<BookmarkButton bookmarks={one} canEdit />)).toBe('')
  })

  it('keeps the card while the last deleted one can still be put back', () => {
    const html = renderToStaticMarkup(<Bookmarks bookmarks={state([], mk(1, 75))} canEdit onPlay={() => {}} />)
    expect(html).toContain('Undo')
  })

  it('a viewer who cannot save still sees saved bookmarks, without the tap', () => {
    const html = renderToStaticMarkup(<Bookmarks bookmarks={state([mk(1, 5)])} canEdit={false} onPlay={() => {}} />)
    expect(html).toContain('data-testid="watch-bookmarks"')
    expect(html).not.toContain('Bookmark this moment')
  })

  it('puts a restored bookmark back in time order, ties by id', () => {
    expect(withBookmark([mk(1, 5), mk(3, 20)], mk(2, 10)).map((b) => b.id)).toEqual([1, 2, 3])
    expect(withBookmark([mk(4, 10)], mk(2, 10)).map((b) => b.id)).toEqual([2, 4])
  })
})
