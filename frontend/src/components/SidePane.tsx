// SidePane: a page's sections as a list on the left (Tabs with `side`) and the one on show on the right.
// With `phoneList`, a phone shows the list alone, and a tap opens that section on its own page with a Back row.
import { useState, type ReactNode } from 'react'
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
  // No list yet (still loading) or only one section: no empty column beside the content.
  if (!nav) return <>{children}</>
  const listMode = !!phoneList && phone
  return (
    <PhoneListContext.Provider value={listMode ? { opened, open: () => setOpened(true), back: () => setOpened(false) } : null}>
      <div className="ui-sidepane" data-phone-page={listMode ? (opened ? 'page' : 'list') : undefined}>
        <div className="ui-sidepane-nav">{nav}</div>
        <div className="ui-sidepane-body">{children}</div>
      </div>
    </PhoneListContext.Provider>
  )
}
