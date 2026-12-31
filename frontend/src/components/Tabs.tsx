/*
 * Tabs: the row of tabs above a page's panels (Settings, Diagnostics).
 *
 *   <Tabs label="Settings" idPrefix="settings" tabs={[{ id: 'a', label: 'A' }]} active="a" onSelect={set} />
 *   <div id={tabPanelId('settings', 'a')} role="tabpanel" aria-labelledby={tabButtonId('settings', 'a')} hidden={active !== 'a'}>
 *
 * Props
 *   tabs      id + label; optional `count` (a neutral number, e.g. search hits) and
 *             `attention` (a warning number, e.g. problems; announced in the tab's name, as "N to look at" unless
 *             `attentionUnit` names what it counts: `shown` follows the number, `spoken` replaces it in the name) and
 *             `unsaved` (a small dot for edits not saved yet; announced in the tab's name) and
 *             `danger` (a destructive section, drawn red and set apart; keep it last) and
 *             `short` (what a phone, or a row with `shortLabels`, shows when the full label is too long; the full
 *             label stays the accessible name)
 *   idPrefix  makes the DOM ids; the panels use tabButtonId / tabPanelId with the same prefix
 *   onSelect  called on click and on the arrow keys, Home and End (the arrows wrap)
 *
 * Phones (640px and narrower): four tabs or fewer stay one row. Five or more become one picker button that names
 * the current section and opens a list, so no label is cut or scrolled out of sight. `keepRow` opts out, for a tab
 * row inside a sticky panel whose height cannot change (Review tools). `shortLabels` shows the short labels at every
 * width, for a row in a narrow column.
 *
 * `side` draws the tabs as a list down the left of a SidePane on wider screens. On a phone it stays one row that
 * scrolls sideways, never the picker, so switching section is one tap; a SidePane with `phoneList` instead shows the
 * list alone, under the tabs' `group` headings and with the badges in words, and opens a section on its own page.
 */
import { Fragment, useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { useMediaQuery } from '../hooks/useMediaQuery'
import { usePhoneList } from './phoneListContext'
import { badgeWords, phoneRows } from './phoneRows'
import './tabs.css'
import { tabButtonId, tabPanelId } from './tabIds'
import { badgeClass } from './uiClasses'

export type TabInfo<T extends string = string> = { id: T; group?: string; label: string; short?: string; count?: number; attention?: number; attentionUnit?: { shown: string; spoken: string }; unsaved?: boolean; danger?: boolean }

// Four tabs still fit a 390px row with short labels; five do not.
export const PICKER_MIN_TABS = 5
const PHONE_QUERY = '(max-width: 640px)'

// Where the row is short of room a tab with a short label shows it and keeps the full label in the accessible name;
// elsewhere the page holds the full label only, so its text is never doubled.
export function TabLabel<T extends string>({ t, short }: { t: TabInfo<T>; short: boolean }) {
  if (!short || !t.short) return <>{t.label}</>
  return (
    <>
      <span className="ui-tab-full">{t.label}</span>
      <span className="ui-tab-short" aria-hidden="true">{t.short}</span>
    </>
  )
}

function TabMarks<T extends string>({ t }: { t: TabInfo<T> }) {
  return (
    <>
      {t.count !== undefined && <span className="badge section-count">{t.count}</span>}
      {t.unsaved && (
        <span className="ui-tab-dot" data-testid={`tab-unsaved-${t.id}`}>
          <span className="visually-hidden"> (unsaved changes)</span>
        </span>
      )}
    </>
  )
}

function WordBadge<T extends string>({ t }: { t: TabInfo<T> }) {
  const words = badgeWords(t)
  return words && <span className={badgeClass('warn')}>{words}</span>
}

function TabExtras<T extends string>({ t }: { t: TabInfo<T> }) {
  return (
    <>
      <TabMarks t={t} />
      {!!t.attention && (
        <span className={badgeClass('warn')} title={`${t.attention} ${t.attentionUnit?.spoken ?? 'to look at'}`}>
          {t.attention}
          {t.attentionUnit && <span className="ui-tab-unit" aria-hidden="true"> {t.attentionUnit.shown}</span>}
          <span className="visually-hidden"> {t.attentionUnit?.spoken ?? 'to look at'}</span>
        </span>
      )}
    </>
  )
}

// The phone form of a long tab bar. The panels name themselves from tabButtonId, so each tab keeps a hidden label
// under that id while the picker is shown.
export function TabPicker<T extends string>({ tabs, active, onSelect, label, idPrefix }: {
  tabs: TabInfo<T>[]
  active: T
  onSelect: (id: T) => void
  label: string
  idPrefix: string
}) {
  const [open, setOpen] = useState(false)
  const root = useRef<HTMLDivElement>(null)
  const current = tabs.find((t) => t.id === active) ?? tabs[0]
  useEffect(() => {
    if (!open) return
    const away = (ev: Event) => { if (!root.current?.contains(ev.target as Node)) setOpen(false) }
    document.addEventListener('pointerdown', away)
    return () => document.removeEventListener('pointerdown', away)
  }, [open])
  function pick(id: T) {
    setOpen(false)
    if (id !== active) onSelect(id)
  }
  return (
    <div className="ui-tab-picker" ref={root} onKeyDown={(ev) => { if (ev.key === 'Escape') setOpen(false) }}>
      {tabs.map((t) => <span key={t.id} id={tabButtonId(idPrefix, t.id)} hidden>{t.label}</span>)}
      <button
        type="button"
        className="btn ui-tab-picker-btn"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`${label}: ${current.label}`}
        onClick={() => setOpen((o) => !o)}
      >
        <span className="ui-tab-picker-lead" aria-hidden="true">Section</span>
        <span className="ui-tab-picker-current" aria-hidden="true">{current.label}</span>
        <TabExtras t={current} />
        <span className="ui-tab-picker-caret" aria-hidden="true">{open ? '▴' : '▾'}</span>
      </button>
      {open && (
        <div role="listbox" aria-label={label} className="ui-tab-picker-list">
          {tabs.map((t) => (
            <button
              key={t.id}
              type="button"
              role="option"
              aria-selected={t.id === active}
              className="ui-tab-picker-option"
              onClick={() => pick(t.id)}
            >
              <span>{t.label}</span>
              <TabExtras t={t} />
              {t.id === active && <span className="ui-tab-picker-check" aria-hidden="true">✓</span>}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

export function Tabs<T extends string>({ tabs, active, onSelect, label, idPrefix, keepRow, shortLabels, side }: {
  tabs: TabInfo<T>[]
  active: T
  onSelect: (id: T) => void
  label: string
  idPrefix: string
  keepRow?: boolean
  shortLabels?: boolean
  side?: boolean
}) {
  const phone = useMediaQuery(PHONE_QUERY)
  const phoneList = usePhoneList()
  const vertical = side && !phone
  // A section picked off-screen in the scrolling phone row (a search hit, a link) slides into view. Only the row
  // scrolls: moving the page here would jump it on load.
  useEffect(() => {
    if (!side || !phone) return
    const tab = document.getElementById(tabButtonId(idPrefix, active))
    const row = tab?.parentElement
    if (!tab || !row) return
    if (tab.offsetLeft < row.scrollLeft || tab.offsetLeft + tab.offsetWidth > row.scrollLeft + row.clientWidth) {
      row.scrollLeft = tab.offsetLeft - (row.clientWidth - tab.offsetWidth) / 2
    }
  }, [side, phone, idPrefix, active])
  function onKeyDown(ev: KeyboardEvent<HTMLDivElement>) {
    const at = tabs.findIndex((t) => t.id === active)
    const last = tabs.length - 1
    const next = at === last ? 0 : at + 1
    const prev = at === 0 ? last : at - 1
    // A list down the side also answers Up and Down, the keys a vertical tablist is expected to use.
    const keys: Record<string, number> = { ArrowRight: next, ArrowLeft: prev, Home: 0, End: last }
    if (vertical || phoneList) Object.assign(keys, { ArrowDown: next, ArrowUp: prev })
    const to = keys[ev.key]
    if (to === undefined) return
    ev.preventDefault()
    onSelect(tabs[to].id)
    document.getElementById(tabButtonId(idPrefix, tabs[to].id))?.focus()
  }
  if (side && phone && phoneList) {
    const current = tabs.find((t) => t.id === active) ?? tabs[0]
    if (phoneList.opened) {
      // The panels name themselves from the tab ids, so each keeps a hidden label while the Back row is shown.
      return (
        <div className="ui-phone-back">
          {tabs.map((t) => <span key={t.id} id={tabButtonId(idPrefix, t.id)} hidden>{t.label}</span>)}
          <button type="button" className="ui-phone-back-btn" onClick={phoneList.back}>
            <span aria-hidden="true">‹</span> {label}
          </button>
          <span className="ui-phone-back-current" aria-hidden="true">{current.label}</span>
          <WordBadge t={current} />
        </div>
      )
    }
    return (
      <div role="tablist" aria-label={label} aria-orientation="vertical" className="ui-phone-list" onKeyDown={onKeyDown}>
        {phoneRows(tabs).map(({ tab: t, heading }) => (
          <Fragment key={t.id}>
            {heading && <div role="presentation" className="ui-tab-group">{heading}</div>}
            <button
              id={tabButtonId(idPrefix, t.id)}
              type="button"
              role="tab"
              aria-selected={t.id === active}
              aria-controls={tabPanelId(idPrefix, t.id)}
              className={t.danger ? 'ui-phone-row ui-phone-row-danger' : 'ui-phone-row'}
              onClick={() => { onSelect(t.id); phoneList.open() }}
            >
              <span className="ui-phone-row-label">{t.label}<TabMarks t={t} /><WordBadge t={t} /></span>
              <span className="ui-phone-row-chevron" aria-hidden="true">›</span>
            </button>
          </Fragment>
        ))}
      </div>
    )
  }
  if (phone && !keepRow && !side && tabs.length >= PICKER_MIN_TABS) {
    return <TabPicker tabs={tabs} active={active} onSelect={onSelect} label={label} idPrefix={idPrefix} />
  }
  return (
    <div
      role="tablist"
      aria-label={label}
      aria-orientation={vertical ? 'vertical' : undefined}
      className={side ? `ui-tabs ${vertical ? 'ui-tabs-side' : 'ui-tabs-scroll'}` : 'ui-tabs'}
      onKeyDown={onKeyDown}
    >
      {tabs.map((t, i) => (
        <Fragment key={t.id}>
          {vertical && t.group && t.group !== tabs[i - 1]?.group && <div role="presentation" className="ui-tab-group">{t.group}</div>}
          <button
            id={tabButtonId(idPrefix, t.id)}
            type="button"
            role="tab"
            aria-selected={t.id === active}
            aria-controls={tabPanelId(idPrefix, t.id)}
            tabIndex={t.id === active ? 0 : -1}
            className={t.danger ? 'ui-tab ui-tab-danger' : 'ui-tab'}
            onClick={() => onSelect(t.id)}
          >
            <TabLabel t={t} short={phone || !!shortLabels} />
            <TabExtras t={t} />
          </button>
        </Fragment>
      ))}
    </div>
  )
}
