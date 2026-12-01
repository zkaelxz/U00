import { useState } from 'react'

import { buttonClass } from '../../components/uiClasses'
import { canFetchList, fetchPhoneSeries } from '../../phoneList'
import { chapterCount, newChapters, noteSeen, untrack, usePhoneTracked, type TrackedPhoneSeries } from '../../phoneTracked'
import { applyView, type FollowView } from '../following/followView'
import { PhoneSeries } from './PhoneSeries'

/** Series tracked on this phone, for the Following page: they open the phone's own series page and reader. Nothing shows outside the app. */
export function PhoneTracked({ view, query }: { view: FollowView; query: string }) {
  const [tracked, setTracked] = usePhoneTracked()
  const [open, setOpen] = useState<TrackedPhoneSeries | null>(null)
  // Chapter counts the phone found when it last looked, by series address; empty until "Check" runs.
  const [latest, setLatest] = useState<Record<string, number>>({})
  const [checking, setChecking] = useState(false)
  if (!canFetchList() || tracked.length === 0) return null
  if (open) return <PhoneSeries url={open.url} name={open.title} site={open.site} onBack={() => setOpen(null)} />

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
  const items = tracked.map((t, order) => ({ t, title: t.title, unread: newChapters(t, latest[t.url] ?? t.known), started: t.lastRead !== '', order }))
  const shown = applyView(items, view, query)
  return (
    <section aria-label="Tracked on this phone">
      <h2 className="subhead">Tracked on this phone</h2>
      <ul className={`following-grid mode-${view.mode}`} style={view.cols ? ({ '--following-cols': view.cols } as React.CSSProperties) : undefined} data-testid="phone-tracked">
        {shown.map(({ t, unread: fresh }) => {
          return (
            <li key={t.url} className="following-card">
              <a href="#/following" aria-label={t.title} onClick={(e) => { e.preventDefault(); setTracked(noteSeen(t.url, {})); setOpen(t) }}>
                {t.cover ? <img className="source-cover" src={t.cover} alt="" loading="lazy" decoding="async" referrerPolicy="no-referrer" /> : <span className="source-cover" />}
                <strong>{t.title}</strong>
              </a>
              {view.showUnread && fresh > 0 && <span className="following-unread" aria-label={`${fresh} new chapters`}>{fresh}</span>}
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
