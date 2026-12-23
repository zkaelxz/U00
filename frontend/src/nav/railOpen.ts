/*
 * When the floating dock shows its labelled rows. CSS :hover and :focus-within could not express this: a mouse click on a
 * link or toggle leaves focus inside, so the dock stayed open after the pointer left until the person clicked the page.
 * Pointer leave closes after a short delay unless keyboard focus is inside; focus from a mouse click does not count.
 * Touch has neither, so a press on the Menu button pins the rows open until something closes them.
 */
export const RAIL_CLOSE_DELAY_MS = 300

interface RailOpenController {
  pointerEnter(): void
  pointerLeave(): void
  /** `keyboard` is whether the focused element matches :focus-visible. */
  focusIn(keyboard: boolean): void
  focusOut(): void
  /** The Menu button: pins the rows open, or closes them if already pinned. */
  toggle(): void
  /** Close whatever holds it open: Esc, navigation, the Menu button. */
  close(): void
  /** A press outside the dock (tapping the page on touch). */
  pressOutside(): void
  dispose(): void
}

export function createRailOpen(setOpen: (open: boolean) => void): RailOpenController {
  let pointerInside = false
  let keyboardFocus = false
  let pinned = false
  let timer: ReturnType<typeof setTimeout> | null = null

  const clear = () => {
    if (timer !== null) clearTimeout(timer)
    timer = null
  }
  const sync = () => setOpen(pinned || pointerInside || keyboardFocus)
  const close = () => {
    clear()
    pinned = false
    pointerInside = false
    keyboardFocus = false
    sync()
  }

  return {
    pointerEnter() {
      clear()
      pointerInside = true
      sync()
    },
    pointerLeave() {
      pointerInside = false
      clear()
      if (keyboardFocus) return
      timer = setTimeout(() => {
        timer = null
        sync()
      }, RAIL_CLOSE_DELAY_MS)
    },
    focusIn(keyboard) {
      if (!keyboard) return
      clear()
      keyboardFocus = true
      sync()
    },
    focusOut() {
      keyboardFocus = false
      if (!pointerInside) sync()
    },
    toggle() {
      if (pinned) return close()
      clear()
      pinned = true
      sync()
    },
    close,
    pressOutside: close,
    dispose: clear,
  }
}
