/* Online History (#/online-history): chapters opened on this device, newest first, grouped by day. Tap to continue. */
import { useState } from 'react'

import { ButtonLink } from '../components/Button'
import { ConfirmButton } from '../components/ConfirmButton'
import { EmptyState } from '../components/EmptyState'
import { PageShell } from '../components/PageShell'
import { buttonClass } from '../components/uiClasses'
import { browserStorage, usePersistedState } from '../hooks/usePersistedState'
import { historyRows, loadReads, type HistoryRow } from '../phoneReads'
import { PAGE_NAMES } from '../nav/navItems'
import { routeHref } from '../router'
import { OnlineSegment } from './libraryNav/OnlineSegment'
import { PhoneSeries } from './sources/PhoneSeries'
import { SearchCover } from './sources/SearchCover'
import { canReadInApp, listWebReads, loadReadList, neighbours, sourceReadHref, type WebRead } from './sources/sourceReadLogic'
import './sources/phone-reader.css'

const day = (at: number) => new Date(at).toLocaleDateString(undefined, { weekday: 'long', month: 'short', day: 'numeric' })

// Chapters opened in the phone app and in the web reader are stored differently.
type Row = { at: number } & ({ phone: HistoryRow } | { web: WebRead })

const readRows = (): Row[] => [
  ...historyRows(loadReads()).map((phone) => ({ at: phone.at, phone })),
  ...listWebReads(browserStorage()).map((web) => ({ at: web.at, web })),
].sort((a, b) => b.at - a.at)

export default function OnlineHistoryPage() {
  // Clearing only hides what is older: places to resume from and read marks stay as they were.
  const [clearedAt, setClearedAt] = usePersistedState('readOnline.clearedAt', 0)
  const [all, setAll] = useState(readRows)
  const rows = all.filter((r) => r.at > clearedAt)
  const [open, setOpen] = useState<HistoryRow | null>(null)
  // This page stays mounted under an open series, and what is read there changes the rows.
  if (open) return <PhoneSeries url={open.url} name={open.title} site={open.site} openChapter={open.chapter} onBack={() => { setAll(readRows()); setOpen(null) }} />
  const groups: { label: string; rows: Row[] }[] = []
  for (const r of rows) {
    const label = day(r.at)
    const last = groups[groups.length - 1]
    if (last?.label === label) last.rows.push(r)
    else groups.push({ label, rows: [r] })
  }
  return (
    <PageShell width="wide" title={PAGE_NAMES.recent} label={PAGE_NAMES.recent} meta="Kept in this browser; chapters read on the web aren't synced to your other devices." back={<OnlineSegment current="history" />}>
      {rows.length === 0 && (
        <EmptyState variant="first-run" testId="online-history-empty" action={<ButtonLink href={routeHref({ name: 'sources' })}>Browse for a series</ButtonLink>}>
          Nothing read yet: chapters you open from {PAGE_NAMES.tracked} or {PAGE_NAMES.browse} show up here.
        </EmptyState>
      )}
      {groups.map((g) => (
        <section key={g.label} aria-label={g.label}>
          <h2 className="subhead online-history-day">{g.label}</h2>
          <ul className="browse-sites">
            {g.rows.map((r) => ('phone' in r
              ? <PhoneRow key={r.phone.url} row={r.phone} onOpen={() => setOpen(r.phone)} />
              : <WebRow key={`${r.web.source}/${r.web.series}`} row={r.web} />))}
          </ul>
        </section>
      ))}
      {rows.length > 0 && (
        <div className="actions">
          <ConfirmButton name="Read online history" label="Clear history…" ariaLabel="Clear Read online history" verb="clear" onConfirm={() => setClearedAt(Date.now())} />
        </div>
      )}
    </PageShell>
  )
}

function PhoneRow({ row, onOpen }: { row: HistoryRow; onOpen: () => void }) {
  return (
    <li className="online-history-row">
      <a href="#/online-history" aria-label={`Continue ${row.title}`} onClick={(e) => { e.preventDefault(); onOpen() }}>
        {row.cover ? <img className="source-cover" src={row.cover} alt="" loading="lazy" decoding="async" referrerPolicy="no-referrer" /> : <span className="source-cover" />}
        <span className="online-history-name"><strong>{row.title}</strong><span className="muted">{row.site.name}</span></span>
      </a>
      <button type="button" className={buttonClass('secondary', 'sm')} aria-label={`Continue ${row.title}`} onClick={onOpen}>Continue</button>
    </li>
  )
}

function WebRow({ row }: { row: WebRead }) {
  // A moved series can be on a site whose chapters aren't read in the app: its page is as close as this gets.
  const [action, href] = canReadInApp(row.source)
    ? ['Continue', sourceReadHref(row.source, row.series, row.chapter, row.page)]
    : ['Open', routeHref({ name: 'sources', open: { source: row.source, series_id: row.series, title: row.title } })]
  const chapter = neighbours(loadReadList(browserStorage(), row.source, row.series), row.chapter).title
  return (
    <li className="online-history-row">
      <a href={href} aria-label={`${action} ${row.title}`}>
        <SearchCover entry={{ source: row.source, series_id: row.series, cover_url: '' }} />
        <span className="online-history-name"><strong>{row.title}</strong><span className="muted">{row.site} · {chapter}, page {row.page}</span></span>
      </a>
      <ButtonLink variant="secondary" size="sm" href={href} aria-label={`${action} ${row.title}`}>{action}</ButtonLink>
    </li>
  )
}
