import type { Dispatch, RefObject, SetStateAction } from 'react'

import type { PlayerMediaKind } from '../../../../api/media'
import { useKeyScope } from '../../../../hooks/useKeyScope'
import { useShortcut } from '../../../../hooks/useShortcut'
import type { ReviewLine, SpeakerGuess } from '../../../../types/review'
import type { EditState, RowActions } from './LineRow'
import type { createLinesController } from './linesController'
import type { PlayerHandle } from './Player'
import type { PanelMode } from './reviewLogic'
import type { LineSelection } from './useLineSelection'

const ALL_LINES_ONLY = 'Merge and add work in the All lines view (no filter or search).'
// The line list and the player (with its waveform): where a single key may change or play something.
const KEY_SCOPE = '.review-lines, .review-player, .review-player-panel, .review-float, .review-wave'
// Keys that only move about or open a view; they work from the page too.
const PAGE_KEYS = ['j', 'k', 'n', 'u', 'g', ']', '[', '?', '/', 'h']

interface ReviewShortcutsDeps {
  ctl: ReturnType<typeof createLinesController>
  actions: RowActions
  selection: LineSelection
  player: RefObject<PlayerHandle | null>
  listRef: RefObject<HTMLUListElement | null>
  searchRef: RefObject<HTMLInputElement | null>
  mediaKind: PlayerMediaKind | null
  isPhone: boolean
  sheetOpen: boolean
  keysOpen: boolean
  page: number
  pages: number
  searching: boolean
  limited: boolean
  active: ReviewLine | null
  edit: EditState | null
  ai: { lineId: number; mode: PanelMode } | null
  setAi: Dispatch<SetStateAction<{ lineId: number; mode: PanelMode } | null>>
  setKeysOpen: Dispatch<SetStateAction<boolean>>
  setStatus: Dispatch<SetStateAction<string | null>>
  // The active line's suggested speakers, when it has none yet.
  activeGuesses: SpeakerGuess[]
  noSpeakerCount: number
  unreviewedCount: number
  // Steps to the next (1) or previous (-1) stretch of the audio with no line.
  onGap: (delta: 1 | -1) => void
  // Simple's check queue: R on an unchecked card moves on to the next one, like its "Looks right, next".
  queue?: boolean
  // Opens Find and replace, or goes back to it; null where the view has no control for it.
  openReplace: (() => void) | null
}

// The Review editor's keyboard map (J/K, arrows, E, M, A, timing nudges, ...).
export function useReviewShortcuts(deps: ReviewShortcutsDeps) {
  const {
    ctl, actions, selection, player, listRef, searchRef, mediaKind, isPhone, sheetOpen, keysOpen,
    page, pages, searching, limited, active, edit, ai, setAi, setKeysOpen, setStatus, activeGuesses, noSpeakerCount, unreviewedCount, onGap, queue = false, openReplace,
  } = deps
  const toggleFocusedRow = (target: HTMLElement) => {
    const id = target.matches?.('.review-line') ? Number(target.getAttribute('data-line-id')) : NaN
    if (Number.isNaN(id)) return false
    // A queue card has no tick box, so a tick there would fill the selection bar with nothing to see ticked. The key is
    // still taken: left to the browser it scrolls the page a screen and the open card out of sight.
    if (!queue) selection.toggle(id)
    return true
  }
  const { inScope } = useKeyScope(KEY_SCOPE)
  useShortcut((combo, { inText, event }) => {
    // A dialog can sit inside the key scope (Frame timing is drawn under the waveform) and belong to no state here, so ask
    // the page: no key may change the lines behind a modal.
    if (sheetOpen || keysOpen || document.querySelector('dialog[open]')) return false
    if (combo === 'alt+ ') {
      if (!mediaKind) return false
      player.current?.togglePlay()
      return true
    }
    if (inText) return false
    const target = event.target as HTMLElement
    const inList = target === document.body || !!listRef.current?.contains(target)
    const onRow = target === document.body || target.matches?.('.review-line')
    const isControl = !!target.closest?.('input, select')
    const singleKey = combo.length === 1 || ['enter', 'shift+ ', 'shift+delete'].includes(combo)
    if (singleKey && !PAGE_KEYS.includes(combo) && !inScope(target)) return false
    switch (combo) {
      case 'arrowdown':
      case 'arrowup':
        if (!inList || isControl) return false
        ctl.move(combo === 'arrowdown' ? 1 : -1)
        return true
      case 'j':
      case 'k':
        ctl.move(combo === 'j' ? 1 : -1)
        return true
      case 'alt+arrowdown':
      case 'alt+arrowup':
        void ctl.moveFlagged(combo === 'alt+arrowdown' ? 1 : -1)
        return true
      case 'n':
        if (!noSpeakerCount) return false
        void ctl.moveFlagged(event.shiftKey ? -1 : 1, 'no_speaker')
        return true
      case 'u':
        if (!unreviewedCount) return false
        void ctl.moveFlagged(event.shiftKey ? -1 : 1, 'unreviewed')
        return true
      case 'g':
        if (!mediaKind) return false
        onGap(event.shiftKey ? -1 : 1)
        return true
      case ']':
      case '[': {
        const p = page + (combo === ']' ? 1 : -1)
        if (searching || p < 1 || p > pages) return false
        void ctl.goPage(p, 'first')
        return true
      }
      case '/':
        if (isPhone && !searchRef.current) return false
        searchRef.current?.focus()
        return true
      case 'h':
        if (!openReplace) return false
        openReplace()
        return true
      case '?':
        setKeysOpen(true)
        return true
    }
    if (!active) return false
    switch (combo) {
      case 'enter':
        if (!onRow) return false
        void ctl.openEdit(active.id)
        return true
      case 'e':
        void ctl.openEdit(active.id)
        return true
      case 'd':
        actions.toggleDetails(active.id)
        return true
      case ' ': {
        if (!onRow) return false
        // With media, Space on a row keeps playing the line (Shift+Space ticks it).
        if (mediaKind) {
          player.current?.toggleLine(active)
          return true
        }
        return toggleFocusedRow(target)
      }
      case 'shift+ ':
        return toggleFocusedRow(target)
      case 'l':
        if (!mediaKind) return false
        player.current?.toggleLoop()
        return true
      case 's':
      case 't': {
        if (!mediaKind || !player.current) return false
        const now = player.current.getCurrentTime()
        ctl.setTiming(active.id, combo === 's' ? 'start' : 'end', () => now)
        return true
      }
      case 'z':
      case 'x':
      case 'c':
      case 'v': {
        const step = event.shiftKey ? 0.5 : 0.1
        const delta = combo === 'z' || combo === 'c' ? -step : step
        const field = combo === 'z' || combo === 'x' ? 'start' : 'end'
        ctl.setTiming(active.id, field, (line) => line[field] + delta)
        return true
      }
      case 'm':
      case 'a':
        if (limited) setStatus(ALL_LINES_ONLY)
        else void ctl.openSheet(active.id, combo === 'm' ? 'merge' : 'add')
        return true
      case 'shift+delete':
        void ctl.openSheet(active.id, 'menu', { armDelete: true })
        return true
      // O, not ".": "," and "." step through shot changes on the waveform.
      case 'o':
        void ctl.openSheet(active.id, 'menu')
        return true
      case 'f':
        if (!active.flag) return false
        actions.dismissFlag(active.id)
        return true
      case 'r':
        if (!active.en) return false
        // A card just checked stays listed until the queue reloads: a second R must not uncheck it (Undo does that).
        if (!queue) actions.setReviewed(active.id, !active.reviewed)
        else if (!active.reviewed) actions.reviewAndNext(active.id)
        return true
      case 'i':
        if (!active.en) return false
        actions.setAi(active.id, 'improve')
        return true
      case 'w':
        actions.setAi(active.id, 'explain')
        return true
      case '1':
      case '2':
      case '3': {
        const guess = activeGuesses[Number(combo) - 1]
        if (!guess) return false
        // Filling blanks is a run over many lines, so the key moves on like Enter does while editing; a queue card
        // that leaves on the reload already opens the next card.
        void actions.acceptSpeaker(active.id, guess.speaker).then((ok) => {
          if (ok && !queue) void ctl.moveFlagged(1, 'no_speaker')
        })
        return true
      }
      case 'escape':
        if (ai) {
          setAi(null)
          return true
        }
        if (edit || selection.count === 0) return false
        selection.clear()
        return true
    }
    return false
  })
}
