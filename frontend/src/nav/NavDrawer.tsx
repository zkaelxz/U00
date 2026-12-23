/*
 * Left drawer for screens narrower than 900px, opened by the header's Menu button, the phone bar's More or the floating
 * pill's Menu button. The drawer is a
 * modal <dialog>, so the page behind is inert, Esc closes it and the browser
 * returns focus to whatever opened it; the same NavGroups as the dock fill it.
 */
import { useEffect } from 'react'

import { ThemeMenu } from '../components/ThemeMenu'
import { openReportDialog } from '../report/reportDialogStore'
import { trapTabWithin, useModalDialog } from '../hooks/useModalDialog'
import type { Route } from '../router'
import { routeHref } from '../router'
import { navId, visibleRailGroups, type NavContext } from './navItems'
import { navIconPath } from './navIcons'
import { Icon, NavGroups } from './navLinks'
import type { SessionState } from '../hooks/useSession'
import { MoreAccount } from './HeaderEnd'
import { ViewModeSwitch } from './ViewModeSwitch'
import type { ViewMode } from './viewMode'
import './navDrawer.css'

const DRAWER_ID = 'nav-drawer'
const LOCK_CLASS = 'nav-locked'
const FOCUSABLE = 'a[href], button:not([disabled])'

const trapTab = trapTabWithin(FOCUSABLE)

/** The header's hamburger, for pages where the phone bar is not shown. */
export function MenuButton({ open, onOpen }: { open: boolean; onOpen: () => void }) {
  return (
    <button type="button" className="menu-btn" aria-label="Menu" aria-expanded={open} aria-controls={DRAWER_ID} onClick={onOpen}>
      <Icon d="M4 6h16M4 12h16M4 18h16" />
    </button>
  )
}

export const NAV_DRAWER_ID = DRAWER_ID

export function NavDrawer({ route, context, open, onOpenChange, viewMode, onViewMode, session }: { route: Route; context: NavContext; open: boolean; onOpenChange: (open: boolean) => void; viewMode: ViewMode; onViewMode: (m: ViewMode) => void; session: SessionState }) {
  const setOpen = onOpenChange
  const dialog = useModalDialog(open)

  // A modal dialog does not stop the page behind it from scrolling.
  useEffect(() => {
    if (!open) return
    document.documentElement.classList.add(LOCK_CLASS)
    return () => document.documentElement.classList.remove(LOCK_CLASS)
  }, [open])

  // Back/forward and links that change the hash from elsewhere also leave the drawer.
  const routeKey = JSON.stringify(route)
  useEffect(() => setOpen(false), [routeKey, setOpen])

  // Settings sits at the top of the foot, within thumb reach, instead of at the end of the scrolling list.
  const settings = visibleRailGroups(context).flatMap((g) => g.items).find(({ item }) => navId(item) === 'settings')

  return (
    <>
      <dialog
        ref={dialog}
        id={DRAWER_ID}
        className="nav-drawer"
        aria-label="Main menu"
        onCancel={(e) => {
          e.preventDefault()
          setOpen(false)
        }}
        onClose={() => setOpen(false)}
        onKeyDown={trapTab}
        onClick={(e) => {
          if (e.target === e.currentTarget) setOpen(false)
        }}
      >
        {open && (
          <div className="nav-drawer-body">
            <div className="nav-drawer-head">
              <a className="nav-drawer-brand" href={routeHref({ name: 'library' })} onClick={() => setOpen(false)}>
                Baihe Studio
              </a>
              <button type="button" className="nav-drawer-close" aria-label="Close menu" onClick={() => setOpen(false)}>
                ×
              </button>
            </div>
            <NavGroups route={route} context={context} omit="settings" onNavigate={() => setOpen(false)} />
            <div className="nav-drawer-foot">
              {settings && (
                <a className="nav-drawer-settings" href={routeHref(settings.item.target)} aria-current={settings.active.includes(route.name) ? 'page' : undefined} onClick={() => setOpen(false)}>
                  <Icon d={navIconPath(settings.item.label)} />
                  <span>{settings.item.label}</span>
                </a>
              )}
              <ViewModeSwitch mode={viewMode} onChange={onViewMode} />
              <div className="nav-drawer-theme">
                <a className="nav-drawer-help" href={routeHref({ name: 'help' })} onClick={() => setOpen(false)}>Help</a>
                <button type="button" className="nav-drawer-report" aria-label="Report a problem" title="Report a problem" aria-haspopup="dialog" onClick={() => { setOpen(false); openReportDialog() }}>
                  <Icon d="M5 21V4M5 4h11l-2 4 2 4H5" />
                </button>
                <ThemeMenu />
              </div>
              <MoreAccount session={session} />
            </div>
          </div>
        )}
      </dialog>
    </>
  )
}
