/*
 * Floating dock (or, when docked, a full-height rail) for screens 641px and wider: the shared nav groups as icons that
 * open into labelled rows when pointed at or focused (nav/sideNav.css). On a tablet-width window the pill's brand mark is
 * a Menu button, since touch can do neither.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { routeHref, type Route } from '../router'
import type { NavContext } from './navItems'
import { NavGroups } from './navLinks'
import { useMediaQuery } from '../hooks/useMediaQuery'
import { NAV_DOCK_DEFAULT_MIN_WIDTH, NAV_PILL_OPEN_MIN_WIDTH, setNavDock, useNavDock, useNavPosition } from './navDock'
import { NAV_DRAWER_ID } from './NavDrawer'
import { createRailOpen } from './railOpen'
import './sideNav.css'
import './navPosition.css'

const RAIL_ID = 'app-rail'

export function SideNav({ route, context, drawerOpen, onOpenDrawer }: { route: Route; context: NavContext; drawerOpen: boolean; onOpenDrawer: () => void }) {
  const mode = useNavDock()
  const docked = mode !== 'float'
  const minimized = mode === 'minimized'
  const position = useNavPosition()
  // Only the vertical docked menu is a list of labelled rows (each with its icon); a bar, a pill and the minimized rail show icons alone until opened.
  const listed = docked && !minimized && (position === 'left' || position === 'right')
  const [open, setOpen] = useState(false)
  const asideRef = useRef<HTMLElement>(null)
  const [rail] = useState(() => createRailOpen(setOpen))
  const wideEnough = useMediaQuery(`(min-width: ${NAV_DOCK_DEFAULT_MIN_WIDTH}px)`)
  const roomToOpen = useMediaQuery(`(min-width: ${NAV_PILL_OPEN_MIN_WIDTH}px)`)
  const hasMenuButton = !docked && !wideEnough
  const opensDrawer = hasMenuButton && !roomToOpen
  const menuRef = useRef<HTMLButtonElement>(null)

  // Focus goes back to the button only if it was in the menu or nowhere in particular, never off something just pressed.
  const refocusMenu = useCallback(() => {
    const at = document.activeElement
    if (!at || at === document.body || at.id === 'main-content' || asideRef.current?.contains(at)) menuRef.current?.focus({ preventScroll: true })
  }, [])
  const isOpen = () => !!asideRef.current?.classList.contains('is-open')

  useEffect(() => {
    const onPress = (e: PointerEvent) => {
      if (asideRef.current?.contains(e.target as Node)) return
      const wasOpen = isOpen()
      rail.pressOutside()
      // After the click, because the press itself moves focus.
      if (wasOpen && menuRef.current) document.addEventListener('click', refocusMenu, { once: true })
    }
    document.addEventListener('pointerdown', onPress)
    return () => {
      document.removeEventListener('pointerdown', onPress)
      rail.dispose()
    }
  }, [rail, refocusMenu])

  useEffect(() => {
    if (!open || !hasMenuButton) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented || document.querySelector('dialog[open]')) return
      rail.close()
      refocusMenu()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [open, hasMenuButton, rail, refocusMenu])

  // Links inside the menu, Back and Forward all change the route.
  const routeKey = JSON.stringify(route)
  useEffect(() => {
    if (!hasMenuButton || !isOpen()) return
    rail.close()
    refocusMenu()
  }, [routeKey, hasMenuButton, rail, refocusMenu])
  // A window widened past the Menu button has nothing left to unpin it with.
  useEffect(() => {
    if (!hasMenuButton) rail.close()
  }, [hasMenuButton, rail])
  const classes = ['app-rail', docked && 'is-docked', listed && 'is-listed', minimized && 'is-minimized', open && 'is-open'].filter(Boolean).join(' ')
  return (
    <aside
      ref={asideRef}
      id={RAIL_ID}
      className={classes}
      // A touch "enter" is the start of a tap: opening then would move the rows under the finger.
      onPointerEnter={(e) => {
        if (!(hasMenuButton && e.pointerType === 'touch')) rail.pointerEnter()
      }}
      onPointerLeave={rail.pointerLeave}
      // Focus on the Menu button does not open by itself, so Enter on it (and Esc returning to it) do what they say.
      onFocus={(e) => rail.focusIn(e.target !== menuRef.current && e.target.matches(':focus-visible'))}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) rail.focusOut()
      }}
    >
      <p className="rail-brand">
        {hasMenuButton ? (
          <button
            ref={menuRef}
            type="button"
            aria-label="Menu"
            title="Menu"
            aria-expanded={opensDrawer ? drawerOpen : open}
            aria-controls={opensDrawer ? NAV_DRAWER_ID : RAIL_ID}
            onClick={opensDrawer ? onOpenDrawer : rail.toggle}
          >
            <span aria-hidden="true" className="rail-brand-mark">B</span>
            <span className="rail-label">Menu</span>
          </button>
        ) : (
          <a href={routeHref({ name: 'library' })} title="Baihe Studio: Library">
            <span aria-hidden="true" className="rail-brand-mark">B</span>
            <span className="rail-label">Baihe Studio</span>
          </a>
        )}
      </p>
      <NavGroups route={route} context={context} collapsed listed={listed} />
      {docked && (
        <button
          type="button"
          className="rail-toggle rail-collapse"
          aria-pressed={minimized}
          title={minimized ? 'Expand menu' : 'Collapse menu'}
          onClick={() => setNavDock(minimized ? 'docked' : 'minimized')}
        >
          <svg aria-hidden="true" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            {minimized ? <path d="M9 6l6 6-6 6" /> : <path d="M15 6l-6 6 6 6" />}
          </svg>
          <span className="rail-label">{minimized ? 'Expand menu' : 'Collapse menu'}</span>
        </button>
      )}
      <button
        type="button"
        className="rail-toggle rail-dock"
        aria-pressed={docked}
        title={docked ? 'Float menu' : 'Dock menu'}
        onClick={() => setNavDock(docked ? 'float' : 'docked')}
      >
        <svg aria-hidden="true" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <rect x="3" y="4" width="18" height="16" rx="2" />
          <path d="M9 4v16" />
        </svg>
        <span className="rail-label">{docked ? 'Float menu' : 'Dock menu'}</span>
      </button>
    </aside>
  )
}
