import { useCallback, useEffect, type MutableRefObject } from 'react'

import { listAllLines } from '../../../../api/restructure'
import type { ReviewLine } from '../../../../types/review'
import type { EditState } from './LineRow'
import { accountKnown, accountWritesBlocked, editStamp, isOwnEdit, useAccountKnown } from '../../../../hooks/useSession'
import { registerLinesWriter, type LinesController, type LinesState } from './linesController'
import { clashingFields, isDirty, rebaseDraft, type LineDraft } from './reviewDraft'
import { browserSession } from '../../../../api/sessionStore'

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem' | 'key' | 'length'>

interface ParkedDraft {
  base: ReviewLine
  draft: LineDraft
}

const PREFIX = 'baihe.review.draft.'
const parkKey = (dramaId: number, lineId: number) => `${PREFIX}${dramaId}.${lineId}`

export function parkDraft(dramaId: number, edit: EditState, store: Store | null = browserSession()): void {
  try {
    store?.setItem(parkKey(dramaId, edit.lineId), JSON.stringify({ base: edit.base, draft: edit.draft, by: editStamp() }))
  } catch {
    // Storage full or blocked: the unmount save is the only copy.
  }
}

export function unparkDraft(dramaId: number, lineId: number, store: Store | null = browserSession()): void {
  try {
    store?.removeItem(parkKey(dramaId, lineId))
  } catch {
    // Nothing to clear.
  }
}

function isParked(x: unknown): x is ParkedDraft {
  const p = x as ParkedDraft
  return Boolean(p?.base && p.draft) && typeof p.base.id === 'number' && typeof p.draft.en === 'string'
}

/** The first draft parked for this drama, or null. Another account's is dropped. */
export function readParkedDraft(dramaId: number, store: Store | null = browserSession()): ParkedDraft | null {
  if (!store) return null
  try {
    const prefix = `${PREFIX}${dramaId}.`
    // Listed first, because dropping one moves those after it.
    const keys = Array.from({ length: store.length }, (_, i) => store.key(i))
    for (const k of keys) {
      if (!k?.startsWith(prefix)) continue
      const p: unknown = JSON.parse(store.getItem(k) ?? 'null')
      if (isParked(p) && isOwnEdit((p as { by?: unknown }).by)) return p
      store.removeItem(k)
    }
  } catch {
    // Unreadable: nothing to offer.
  }
  return null
}

// The unmount save outlives the panel; a Review opened again meanwhile waits
// for it, so it doesn't offer back a draft that is about to be saved.
const leavingSaves = new Map<number, Promise<unknown>>()

/** Leaving Review with a dirty draft: park it, then save it. Nothing waits for
 *  that save, so the parked copy is what survives a 409 or a lost connection.
 *  Only parked while someone else may be signed in: the save would be theirs. */
export function leaveWithDraft(ctl: LinesController, edit: EditState | null, store: Store | null = browserSession()): Promise<unknown> | null {
  if (!edit || !ctl.stillDirty(edit.lineId)) return null
  const { dramaId } = ctl
  parkDraft(dramaId, edit, store)
  if (accountWritesBlocked()) return null
  const run = ctl.saveEdit().then((ok) => {
    if (ok) unparkDraft(dramaId, edit.lineId, store)
  })
  leavingSaves.set(dramaId, run)
  void run.finally(() => {
    if (leavingSaves.get(dramaId) === run) leavingSaves.delete(dramaId)
  })
  return run
}

/** Opening Review: put a parked draft back in the editor, rebased on the line
 *  as it is now. Dropped when the line is gone or already says the same. */
export async function offerParkedDraft(
  ctl: LinesController,
  cancelled: () => boolean,
  store: Store | null = browserSession(),
  loadLines: (dramaId: number) => Promise<ReviewLine[]> = listAllLines,
): Promise<void> {
  const { dramaId } = ctl
  if (!readParkedDraft(dramaId, store)) return
  await leavingSaves.get(dramaId)
  const parked = readParkedDraft(dramaId, store)
  if (!parked || cancelled()) return
  let fresh: ReviewLine | undefined
  try {
    fresh = (await loadLines(dramaId)).find((l) => l.id === parked.base.id)
  } catch {
    // Kept for the next visit.
    return
  }
  if (cancelled()) return
  if (!fresh) {
    unparkDraft(dramaId, parked.base.id, store)
    ctl.setStatus('An unsaved edit could not be brought back: its line no longer exists.')
    return
  }
  if (clashingFields(parked.base, fresh, parked.draft).length) {
    // Changed elsewhere too: keep the old base, so saving is refused as a
    // conflict instead of overwriting that change unseen.
    if (ctl.restoreDraft(parked.base, parked.draft)) unparkDraft(dramaId, parked.base.id, store)
    return
  }
  const draft = rebaseDraft(parked.base, fresh, parked.draft)
  if (!isDirty(fresh, draft) || ctl.restoreDraft(fresh, draft)) unparkDraft(dramaId, parked.base.id, store)
}

// A dirty draft is not lost silently: leaving the page asks first; leaving
// the stage (unmount) parks it in this tab and saves it, and if that save
// fails, the next visit to Review offers it back.
export function useDraftGuard(edit: EditState | null, st: MutableRefObject<LinesState>, ctl: LinesController) {
  const dirtyNow = edit !== null && isDirty(edit.base, edit.draft)
  useEffect(() => {
    if (!dirtyNow) return
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirtyNow])
  // Read at unmount, not captured at mount: the edit open when the stage closes is the one to park.
  const latestEdit = useCallback(() => st.current.edit, [st])
  useEffect(() => {
    const unregister = registerLinesWriter(ctl)
    return () => {
      unregister()
      leaveWithDraft(ctl, latestEdit())
    }
  }, [ctl, latestEdit])
  // Apart from the effect above, whose cleanup saves: the account becoming known must not count as leaving.
  const known = useAccountKnown()
  useEffect(() => {
    if (!known) return
    let cancelled = false
    void offerParkedDraft(ctl, () => cancelled || !accountKnown())
    return () => {
      cancelled = true
    }
  }, [ctl, known])
}
