/** The Watch page's bookmarks: one tap saves the moment being played, with a note you may add or change; a tap on one plays from there.
 * With none saved there is no card, only the "Bookmark this moment" button under the player; the card comes with the first one. */
import { buttonClass } from '../../components/uiClasses'
import { formatClock } from '../../labels'
import type { BookmarkState } from './useBookmarks'

/** Under the player while nothing is saved: the card's one action, without an empty card. */
export function BookmarkButton({ bookmarks, canEdit }: { bookmarks: BookmarkState; canEdit: boolean }) {
  if (!canEdit || bookmarks.showCard) return null
  return (
    <div className="watch-bookmark-status" data-testid="watch-bookmark-button">
      <button type="button" className={buttonClass()} title="Saves where the sound is now. Each account sees only its own." onClick={() => void bookmarks.add()}>Bookmark this moment</button>
      <p className="watch-now-status" role="status">{bookmarks.status}</p>
    </div>
  )
}

export function Bookmarks({ bookmarks, canEdit, onPlay }: {
  bookmarks: BookmarkState
  canEdit: boolean
  onPlay: (start: number) => void
}) {
  const { items, status, editing, setEditing, deleted, add, saveNote, remove, undoDelete, showCard } = bookmarks
  if (!showCard) return null
  return (
    <section className="card" aria-labelledby="watch-bookmarks-title" data-testid="watch-bookmarks">
      <header className="watch-lines-head">
        <h2 className="card-title" id="watch-bookmarks-title">Bookmarks</h2>
        {canEdit && <button type="button" className={buttonClass()} onClick={() => void add()}>Bookmark this moment</button>}
      </header>
      <div className="watch-bookmark-status">
        <p className="watch-now-status" role="status">{status}</p>
        {deleted && (
          <button type="button" className={buttonClass()} aria-label={`Undo deleting the bookmark at ${formatClock(deleted.at_seconds)}`} onClick={undoDelete}>Undo</button>
        )}
      </div>
      {items.length === 0 ? (
        <p className="muted">Each account sees only its own.</p>
      ) : (
        <ul className="watch-bookmarks">
          {items.map((b) => (
            <li key={b.id}>
              <button type="button" className="watch-bookmark-play" onClick={() => onPlay(b.at_seconds)}>
                <span className="muted">{formatClock(b.at_seconds)}</span> {b.note || <span className="muted">No note</span>}
              </button>
              {canEdit && editing?.id !== b.id && (
                <span className="watch-bookmark-actions">
                  <button type="button" className={buttonClass()} onClick={() => setEditing({ id: b.id, draft: b.note })}>Note</button>
                  <button type="button" className={buttonClass()} aria-label={`Delete the bookmark at ${formatClock(b.at_seconds)}`} onClick={() => void remove(b)}>Delete</button>
                </span>
              )}
              {editing?.id === b.id && (
                <form className="watch-bookmark-edit" onSubmit={(e) => { e.preventDefault(); void saveNote(b.id, editing.draft) }}>
                  <input
                    type="text" maxLength={300} value={editing.draft} autoFocus aria-label="Note"
                    onChange={(e) => setEditing({ id: b.id, draft: e.target.value })}
                    onKeyDown={(e) => { if (e.key === 'Escape') setEditing(null) }}
                  />
                  <button type="submit" className={buttonClass()}>Save</button>
                  <button type="button" className={buttonClass()} onClick={() => setEditing(null)}>Cancel</button>
                </form>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
