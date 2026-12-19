/*
 * PopoverMenu: a role=menu anchored under the button that opened it, for a list of actions on wide screens
 * (a modal sheet there covers the row being worked on).
 *
 *   <PopoverMenu label="Line #5" anchor={button} onClose={close}>
 *     <MenuGroup label="Fix"><MenuItem label="Edit details" keys="D" onSelect={...} /></MenuGroup>
 *     <MenuSeparator />
 *   </PopoverMenu>
 *
 * Arrow keys, Home and End move between items, a letter jumps to the next item starting with it, and Esc or
 * Tab closes it with focus back on the anchor. A click outside closes it; a click on the anchor toggles it.
 */
import { useEffect, useId, useLayoutEffect, useRef, type KeyboardEvent, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

import { KeyHint } from './KeyHint'
import { menuStep, typeAheadIndex } from './popoverMenuLogic'
import './popoverMenu.css'

const GAP = 4
const MARGIN = 8
const MIN_BELOW = 200
const TYPE_AHEAD_MS = 600

interface Props {
  label: string
  anchor: HTMLElement
  onClose: () => void
  // Said above the items (the last action's error): a menu may only hold items, groups and separators.
  notice?: ReactNode
  children: ReactNode
}

const itemsOf = (menu: HTMLElement | null) =>
  menu ? Array.from(menu.querySelectorAll<HTMLElement>('[role="menuitem"]')) : []

// Below the button, where it covers the lines after the row and not the row itself. Above only when there is
// almost no room below (the page can't scroll further) and more above.
function place(box: HTMLElement, anchor: HTMLElement) {
  const r = anchor.getBoundingClientRect()
  const vw = document.documentElement.clientWidth
  const vh = window.innerHeight
  const below = vh - r.bottom - GAP - MARGIN
  const above = r.top - GAP - MARGIN
  const up = box.scrollHeight > below && below < MIN_BELOW && above > below
  box.style.maxHeight = `${up ? above : below}px`
  box.style.top = up ? '' : `${r.bottom + GAP}px`
  box.style.bottom = up ? `${vh - r.top + GAP}px` : ''
  const width = box.offsetWidth
  box.style.left = `${Math.max(MARGIN, Math.min(r.right - width, vw - width - MARGIN))}px`
}

// Scrolls the page so the whole menu fits under the button, as far as the page can scroll and without moving the
// button off the top of the window.
function makeRoom(box: HTMLElement, anchor: HTMLElement) {
  const r = anchor.getBoundingClientRect()
  const short = box.scrollHeight + GAP + MARGIN - (window.innerHeight - r.bottom)
  if (short > 0) window.scrollBy({ top: Math.min(short, Math.max(0, r.top - MARGIN)), behavior: 'instant' })
}

export function PopoverMenu({ label, anchor, onClose, notice, children }: Props) {
  const boxRef = useRef<HTMLDivElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  const closeRef = useRef(onClose)
  const typed = useRef({ text: '', at: 0 })
  useEffect(() => {
    closeRef.current = onClose
  })

  useLayoutEffect(() => {
    const box = boxRef.current
    if (!box) return
    anchor.scrollIntoView({ block: 'nearest' })
    makeRoom(box, anchor)
    const update = () => place(box, anchor)
    update()
    window.addEventListener('resize', update)
    window.addEventListener('scroll', update, true)
    return () => {
      window.removeEventListener('resize', update)
      window.removeEventListener('scroll', update, true)
    }
  }, [anchor])

  useEffect(() => {
    const menu = menuRef.current
    // An item that took focus as it mounted (an armed Delete) keeps it.
    if (menu && !menu.contains(document.activeElement)) itemsOf(menu)[0]?.focus()
    anchor.setAttribute('aria-expanded', 'true')
    const onPointer = (e: PointerEvent) => {
      const t = e.target as Node
      if (!boxRef.current?.contains(t) && !anchor.contains(t)) closeRef.current()
    }
    // Capture on the anchor itself, so its own click (which opens the menu) doesn't reach React and reopen it.
    const onAnchorClick = (e: MouseEvent) => {
      e.stopPropagation()
      closeRef.current()
    }
    document.addEventListener('pointerdown', onPointer)
    anchor.addEventListener('click', onAnchorClick, true)
    return () => {
      document.removeEventListener('pointerdown', onPointer)
      anchor.removeEventListener('click', onAnchorClick, true)
      anchor.setAttribute('aria-expanded', 'false')
      // Focus left with the menu: back to the button. An action that moved focus on (an editor opening) keeps it.
      const active = document.activeElement
      if (!active || active === document.body || menu?.contains(active)) anchor.focus()
    }
  }, [anchor])

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const items = itemsOf(menuRef.current)
    const at = items.indexOf(document.activeElement as HTMLElement)
    let next: number | null = null
    if (e.key === 'Escape' || e.key === 'Tab') {
      e.preventDefault()
      e.stopPropagation()
      onClose()
      return
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Home' || e.key === 'End') {
      next = menuStep(e.key, at, items.length)
    } else if (e.key.length === 1 && e.key !== ' ' && !e.ctrlKey && !e.metaKey && !e.altKey) {
      const now = Date.now()
      typed.current = { text: (now - typed.current.at < TYPE_AHEAD_MS ? typed.current.text : '') + e.key, at: now }
      next = typeAheadIndex(items.map((el) => el.dataset.label ?? el.textContent ?? ''), at, typed.current.text)
    } else {
      return
    }
    e.preventDefault()
    e.stopPropagation()
    if (next !== null) items[next]?.focus()
  }

  return createPortal(
    <div ref={boxRef} className="popmenu">
      {notice}
      <div ref={menuRef} role="menu" aria-label={label} onKeyDown={onKeyDown}>
        {children}
      </div>
    </div>,
    document.body,
  )
}

export function MenuGroup({ label, children }: { label: string; children: ReactNode }) {
  const id = useId()
  return (
    <div role="group" aria-labelledby={id} className="popmenu-group">
      <div role="presentation" id={id} className="popmenu-heading">{label}</div>
      {children}
    </div>
  )
}

export function MenuSeparator() {
  return <div role="separator" className="popmenu-separator" />
}

export interface MenuItemProps {
  label: string
  keys?: string
  // Still focusable while off, so arrowing through the menu finds it and its reason.
  disabled?: boolean
  reason?: string | null
  danger?: boolean
  onSelect: () => void
}

export function MenuItem({ label, keys, disabled, reason, danger, onSelect }: MenuItemProps) {
  return (
    <button
      type="button"
      role="menuitem"
      tabIndex={-1}
      className={danger ? 'popmenu-item popmenu-danger' : 'popmenu-item'}
      data-label={label}
      aria-disabled={disabled || undefined}
      aria-keyshortcuts={keys}
      onClick={disabled ? undefined : onSelect}
    >
      <span className="popmenu-label">
        {label}
        {reason && <span className="popmenu-reason">{reason}</span>}
      </span>
      {keys && <KeyHint keys={keys} />}
    </button>
  )
}
