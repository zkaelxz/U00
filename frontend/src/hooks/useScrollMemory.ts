/** Puts a page back where it was scrolled to when the browser's Back or Forward returns to it. */
import { useEffect } from 'react'

// Marks a history entry this hook has already seen, which is what tells Back or Forward from a new link:
// a hash navigation fires popstate either way, but only an entry visited before carries the mark.
const SEEN = 'baiheScrollSeen'
const WAIT_MS = 3000
const INPUT_EVENTS = ['wheel', 'touchstart', 'pointerdown', 'keydown'] as const

const routeKey = () => window.location.hash || '#/'

function markSeen(): boolean {
  const state = (window.history.state ?? {}) as Record<string, unknown>
  if (state[SEEN]) return true
  window.history.replaceState({ ...state, [SEEN]: true }, '')
  return false
}

/** Watches navigation and returns the clean-up. Exported apart from the hook for its tests. */
export function watchScroll(): () => void {
  const saved = new Map<string, number>()
  let key = routeKey()
  let stopWaiting = () => {}
  const before = window.history.scrollRestoration
  // The browser restores before the page has its data back, and lands short.
  window.history.scrollRestoration = 'manual'
  markSeen()

  const restore = (y: number) => {
    let frame = 0
    const until = Date.now() + WAIT_MS
    const stop = () => {
      cancelAnimationFrame(frame)
      for (const e of INPUT_EVENTS) window.removeEventListener(e, stop, true)
    }
    const step = () => {
      if (document.documentElement.scrollHeight - window.innerHeight >= y) {
        window.scrollTo(0, y)
        stop()
      } else if (Date.now() < until) frame = requestAnimationFrame(step)
      else stop()
    }
    for (const e of INPUT_EVENTS) window.addEventListener(e, stop, true)
    // A frame later, so the page being left is gone and its height can't pass for the one coming.
    frame = requestAnimationFrame(step)
    return stop
  }

  const onPop = () => {
    const next = routeKey()
    const returning = markSeen()
    // Entries a page adds for its own panels keep the address; they are not a move between pages.
    if (next === key) return
    stopWaiting()
    // popstate arrives before the router redraws, so this still reads the page being left.
    saved.set(key, window.scrollY)
    key = next
    const y = returning ? saved.get(next) : undefined
    stopWaiting = y === undefined ? () => {} : restore(y)
  }
  window.addEventListener('popstate', onPop)
  return () => {
    stopWaiting()
    window.removeEventListener('popstate', onPop)
    window.history.scrollRestoration = before
  }
}

export function useScrollMemory(): void {
  useEffect(watchScroll, [])
}
