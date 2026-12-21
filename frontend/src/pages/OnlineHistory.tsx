/* Online History (#/online-history): chapters opened on this phone, newest first, grouped by day. Tap to continue. */
import { useMemo, useState } from 'react'

import { PageShell } from '../components/PageShell'
import { historyRows, loadReads, type HistoryRow } from '../phoneReads'
import { PAGE_NAMES } from '../nav/navItems'
import { OnlineSegment } from './libraryNav/OnlineSegment'
import { PhoneSeries } from './sources/PhoneSeries'
import './sources/phone-reader.css'

const day = (at: number) => new Date(at).toLocaleDateString(undefined, { weekday: 'long', month: 'short', day: 'numeric' })

export default function OnlineHistoryPage() {
  const rows = useMemo(() => historyRows(loadReads()), [])
  const [open, setOpen] = useState<HistoryRow | null>(null)
  if (open) return <PhoneSeries url={open.url} name={open.title} site={open.site} openChapter={open.chapter} onBack={() => setOpen(null)} />
  const groups: { label: string; rows: HistoryRow[] }[] = []
  for (const r of rows) {
    const label = day(r.at)
    const last = groups[groups.length - 1]
    if (last?.label === label) last.rows.push(r)
    else groups.push({ label, rows: [r] })
  }
  return (
    <PageShell width="wide" title={PAGE_NAMES.recent} label={PAGE_NAMES.recent} meta="Chapters you opened on this phone." back={<OnlineSegment current="history" />}>
      {rows.length === 0 && <p className="muted" data-testid="online-history-empty">Nothing read yet. Chapters you open from {PAGE_NAMES.tracked} or {PAGE_NAMES.browse} show up here.</p>}
      {groups.map((g) => (
        <section key={g.label} aria-label={g.label}>
          <h2 className="subhead online-history-day">{g.label}</h2>
          <ul className="browse-sites">
            {g.rows.map((r) => (
              <li key={r.url} className="online-history-row">
                <a href="#/online-history" aria-label={`Continue ${r.title}`} onClick={(e) => { e.preventDefault(); setOpen(r) }}>
                  {r.cover ? <img className="source-cover" src={r.cover} alt="" loading="lazy" decoding="async" referrerPolicy="no-referrer" /> : <span className="source-cover" />}
                  <strong>{r.title}</strong>
                </a>
                <button type="button" className="following-continue" aria-label={`Continue ${r.title}`} onClick={() => setOpen(r)}>▶</button>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </PageShell>
  )
}
