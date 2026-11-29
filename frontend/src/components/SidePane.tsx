// SidePane: a page's sections as a list on the left (Tabs with `side`) and the one on show on the right.
// With `phoneList`, a phone shows the list alone, and a tap opens that section on its own page with a Back row.
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { useMediaQuery } from '../hooks/useMediaQuery'
import { PhoneListContext } from './phoneListContext'
import './tabs.css'

export function SidePane({ nav, children, phoneList, openKey }: {
  nav: ReactNode
  children: ReactNode
  phoneList?: boolean
  /** A link naming a section: while it is set the section opens (and opens again when it changes), so a deep link never lands on the bare list. */
  openKey?: string | null
}) {
  const phone = useMediaQuery('(max-width: 640px)')
  const [opened, setOpened] = useState(openKey != null)
  const [seen, setSeen] = useState(openKey)
  if (seen !== openKey) {
    setSeen(openKey)
    if (openKey != null) setOpened(true)
  }
  const bodyRef = useRef<HTMLDivElement>(null)
  const wasOpened = useRef(opened)
  // The phone's own Back (hardware or browser) must return to the list, not leave the page, so opening adds a history
  // entry that popping removes.
  const open = useCallback(() => {
    setOpened(true)
    window.history.pushState({ phoneSection: true }, '')
  }, [])
  const back = useCallback(() => {
    if (window.history.state?.phoneSection) window.history.back()
    else setOpened(false)
  }, [])
  useEffect(() => {
    if (!phoneList || !phone) return
    const onPop = () => { if (!window.history.state?.phoneSection) setOpened(false) }
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [phoneList, phone])
  // The tapped row or Back button is gone after the switch, so focus would fall to the page: move it to where the
  // person is now (the section, or the row they came from).
  useEffect(() => {
    if (wasOpened.current === opened) return
    wasOpened.current = opened
    window.scrollTo(0, 0)
    if (opened) bodyRef.current?.focus({ preventScroll: true })
    else document.querySelector<HTMLElement>('.ui-phone-row[aria-selected="true"]')?.focus({ preventScroll: true })
  }, [opened])
  // No list yet (still loading) or only one section: no empty column beside the content.
  if (!nav) return <>{children}</>
  const listMode = !!phoneList && phone
  return (
    <PhoneListContext.Provider value={listMode ? { opened, open, back } : null}>
      <div className="ui-sidepane" data-phone-page={listMode ? (opened ? 'page' : 'list') : undefined}>
        <div className="ui-sidepane-nav">{nav}</div>
        <div className="ui-sidepane-body" ref={bodyRef} tabIndex={listMode ? -1 : undefined}>{children}</div>
      </div>
    </PhoneListContext.Provider>
  )
}
