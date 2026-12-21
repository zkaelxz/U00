import { useEffect, useState } from 'react'

import { buttonClass } from '../../components/uiClasses'
import { canFetchList, fetchPhoneSeries } from '../../phoneList'
import { chapterCount, noteSeen, untrack, usePhoneTracked, type TrackedPhoneSeries } from '../../phoneTracked'
import { loadReads, readCount, unreadChapters } from '../../phoneReads'
import { applyView, type FollowView } from '../following/followView'
import { PhoneSeries, RESUME } from './PhoneSeries'
import { syncPhone } from '../../phoneSync'
import { TRACKED_KEY } from '../../phoneTracked'
import { browserStorage, readPref } from '../../hooks/usePersistedState'
import { useAccountKnown } from '../../hooks/useSession'

/** Series tracked on this phone, for the Following page: they open the phone's own series page and reader. Nothing shows outside the app. */
export function PhoneTracked({ view, query }: { view: FollowView; query: string }) {
  const [tracked, setTracked] = usePhoneTracked()
  const [open, setOpen] = useState<{ series: TrackedPhoneSeries; resume: boolean } | null>(null)
  const [, redraw] = useState(0)
  const known = useAccountKnown()
  // Trades changes with the PC on opening Following and on coming back from a series; what the PC held fills in a fresh phone.
  useEffect(() => {
    if (!canFetchList() || open || !known) return
    let live = true
    void syncPhone().then((changed) => {
      if (live && changed) { setTracked(readPref<TrackedPhoneSeries[]>(browserStorage(), TRACKED_KEY, [])); redraw((n) => n + 1) }
    })
    return () => { live = false }
  }, [open, known, setTracked])
  const reads = loadReads()
  // Chapter counts the phone found when it last looked, by series address; empty until "Check" runs.
  const [latest, setLatest] = useState<Record<string, number>>({})
  const [checking, setChecking] = useState(false)
  if (!canFetchList() || tracked.length === 0) return null
  if (open) return <PhoneSeries url={open.series.url} name={open.series.title} site={open.series.site} openChapter={open.resume ? RESUME : undefined} onBack={() => setOpen(null)} />

  // One series at a time: each read opens the site in the hidden view.
  const check = async () => {
    setChecking(true)
    try {
      for (const t of tracked) {
        const series = await fetchPhoneSeries(t.url)
        if (series.chapters.length > 0) setLatest((cur) => ({ ...cur, [t.url]: chapterCount(series) }))
      }
    } finally {
      setChecking(false)
    }
  }
  const items = tracked.map((t, order) => ({ t, title: t.title, unread: unreadChapters(reads[t.url], latest[t.url] ?? t.known), started: t.lastRead !== '' || readCount(reads[t.url]) > 0, order, lastRead: reads[t.url]?.lastAt ?? 0 }))
  const shown = applyView(items, view, query)
  return (
    <section aria-label="Tracked on this phone">
      <h2 className="subhead">Tracked on this phone</h2>
      <ul className={`following-grid mode-${view.mode}`} style={view.cols ? ({ '--following-cols': view.cols } as React.CSSProperties) : undefined} data-testid="phone-tracked">
        {shown.map(({ t, unread: fresh }) => {
          return (
            <li key={t.url} className="following-card">
              <a href="#/following" aria-label={t.title} onClick={(e) => { e.preventDefault(); setTracked(noteSeen(t.url, {})); setOpen({ series: t, resume: false }) }}>
                {t.cover ? <img className="source-cover" src={t.cover} alt="" loading="lazy" decoding="async" referrerPolicy="no-referrer" /> : <span className="source-cover" />}
                <strong>{t.title}</strong>
              </a>
              {view.showUnread && fresh > 0 && <span className="following-unread" aria-label={`${fresh} new chapters`}>{fresh}</span>}
              {view.showContinue && <button type="button" className="following-continue" aria-label={`Continue ${t.title}`} onClick={() => { setTracked(noteSeen(t.url, {})); setOpen({ series: t, resume: true }) }}>▶</button>}
              <button type="button" className={buttonClass('secondary')} aria-label={`Stop tracking ${t.title}`} onClick={() => setTracked(untrack(tracked, t.url))}>Stop tracking</button>
            </li>
          )
        })}
      </ul>
      <div className="actions">
        <button type="button" className={buttonClass('secondary')} disabled={checking} onClick={() => void check()}>{checking ? 'Checking…' : 'Check for new chapters'}</button>
      </div>
    </section>
  )
}
