import { useEffect, useRef } from 'react'

/**
 * A <details> menu that closes on a click elsewhere or Escape (focus returns
 * to its summary), like a native menu. Attach the ref to the <details>.
 */
export function useDetailsMenu() {
  const ref = useRef<HTMLDetailsElement>(null)
  useEffect(() => {
    // On click, not pointerdown: an open panel can make the page scrollable, and closing it before the button's mouseup shifts the page and loses the click. The event path is read because the clicked control may already be gone from the panel.
    const close = (e: Event) => {
      const el = ref.current
      if (!el?.open) return
      if (e instanceof KeyboardEvent) {
        if (e.key !== 'Escape') return
        el.open = false
        el.querySelector('summary')?.focus()
      } else if (!e.composedPath().includes(el)) el.open = false
    }
    document.addEventListener('click', close)
    document.addEventListener('keydown', close)
    return () => {
      document.removeEventListener('click', close)
      document.removeEventListener('keydown', close)
    }
  }, [])
  return ref
}
