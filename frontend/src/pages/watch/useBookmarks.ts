/** The Watch page's bookmark list and its saves, shared by the button under the player and the card below. */
import { useCallback, useEffect, useRef, useState, type RefObject } from 'react'

import { ApiError } from '../../api/client'
import { readerApi } from '../../api/reader'
import { formatClock } from '../../labels'
import type { WatchBookmark } from '../../types/reader'
import { withBookmark } from './bookmarkList'

const FAILED = 'The bookmark could not be saved. Try again in a moment.'
// Long enough to notice a slip and tap Undo, short enough that the line does not linger.
const UNDO_MS = 8000

export function useBookmarks(dramaId: number, mediaRef: RefObject<HTMLMediaElement | null>) {
  const [items, setItems] = useState<WatchBookmark[]>([])
  const [status, setStatus] = useState('')
  const [editing, setEditing] = useState<{ id: number; draft: string } | null>(null)
  // Delete is one tap, so the last deleted bookmark (with its note) can be put back for a few seconds.
  const [deletedIn, setDeleted] = useState<{ dramaId: number; bookmark: WatchBookmark } | null>(null)
  // Another title's offer must not restore into this one if the page switches titles without remounting.
  const deleted = deletedIn?.dramaId === dramaId ? deletedIn.bookmark : null
  const undoTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const clearUndo = useCallback(() => {
    if (undoTimer.current) clearTimeout(undoTimer.current)
    undoTimer.current = null
    setDeleted(null)
  }, [])
  const offerUndo = useCallback((b: WatchBookmark) => {
    if (undoTimer.current) clearTimeout(undoTimer.current)
    setDeleted({ dramaId, bookmark: b })
    undoTimer.current = setTimeout(clearUndo, UNDO_MS)
  }, [clearUndo, dramaId])
  useEffect(() => () => { if (undoTimer.current) clearTimeout(undoTimer.current) }, [])

  useEffect(() => {
    let cancelled = false
    readerApi.bookmarks(dramaId).then((r) => !cancelled && setItems(r.bookmarks), () => undefined) // bookmarks are optional
    return () => {
      cancelled = true
    }
  }, [dramaId])

  const run = useCallback(async (work: () => Promise<void>) => {
    setStatus('')
    try {
      await work()
    } catch (e) {
      setStatus(e instanceof ApiError && e.status === 409 ? e.message : FAILED)
    }
  }, [])

  const add = () => run(async () => {
    const at = mediaRef.current?.currentTime ?? 0
    const saved = await readerApi.addBookmark(dramaId, at)
    setItems((all) => withBookmark(all, saved))
    setStatus(`Bookmarked ${formatClock(saved.at_seconds)}.`)
  })

  const saveNote = (id: number, note: string) => run(async () => {
    const saved = await readerApi.setBookmarkNote(dramaId, id, note)
    setItems((all) => all.map((b) => (b.id === id ? saved : b)))
    setEditing(null)
  })

  const remove = (b: WatchBookmark) => run(async () => {
    await readerApi.deleteBookmark(dramaId, b.id)
    setItems((all) => all.filter((x) => x.id !== b.id))
    setEditing(null)
    offerUndo(b)
    setStatus(`Bookmark at ${formatClock(b.at_seconds)} deleted.`)
  })

  const undoDelete = () => {
    if (!deleted) return
    const gone = deleted
    // Taken out before the request so a second tap cannot restore it twice; a failure offers it again.
    clearUndo()
    void run(async () => {
      try {
        const saved = await readerApi.addBookmark(dramaId, gone.at_seconds, gone.note)
        setItems((all) => withBookmark(all, saved))
        setStatus(`Bookmark at ${formatClock(saved.at_seconds)} restored.`)
      } catch (e) {
        offerUndo(gone)
        throw e
      }
    })
  }

  // The card stays while the last one's Undo is offered, so the Undo can still be reached.
  const showCard = items.length > 0 || deleted !== null
  return { items, status, editing, setEditing, deleted, add, saveNote, remove, undoDelete, showCard }
}

export type BookmarkState = ReturnType<typeof useBookmarks>
