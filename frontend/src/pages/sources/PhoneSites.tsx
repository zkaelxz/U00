import { useEffect, useState } from 'react'

import { listPhoneSites } from '../../api/phoneSites'
import { buttonClass } from '../../components/uiClasses'
import { usePersistedState } from '../../hooks/usePersistedState'
import { canFetchList, fetchPhoneList, fetchPhoneSeries, titleMatches, type PhonePage } from '../../phoneList'
import { chapterCount, newChapters, noteSeen, untrack, usePhoneTracked } from '../../phoneTracked'
import { PhoneSeries } from './PhoneSeries'

/** A site only the phone's own web view can read: saved once on the PC (Sources settings, "Phone sites"), or kept from before on this phone only. */
export type PhoneSite = { name: string; url: string; lang: string }

const LANGS: [string, string][] = [['en', 'English'], ['ko', 'Korean'], ['ja', 'Japanese'], ['zh', 'Chinese']]

/** The phone-only sites, listed right under the other sites in "Browse a site". Nothing shows outside the app. */
export function PhoneSites({ onOpen }: { onOpen: (s: PhoneSite, open?: { url: string; title: string }) => void }) {
  // Sites an older version of this page saved on this phone still show; adding one now happens on the PC.
  const [own, setOwn] = usePersistedState<PhoneSite[]>('browse.phoneSites', [])
  const [saved, setSaved] = useState<PhoneSite[]>([])
  const [tracked, setTracked] = usePhoneTracked()
  // Chapter counts the phone found when it last looked, by series address; empty until "Check" runs.
  const [latest, setLatest] = useState<Record<string, number>>({})
  const [checking, setChecking] = useState(false)
  const here = canFetchList()
  useEffect(() => {
    // A server without the list (an older PC) answers an error: the phone then shows only its own.
    if (here) void listPhoneSites().then((rows) => setSaved(rows.map(({ name, url, lang }) => ({ name, url, lang }))), () => undefined)
  }, [here])
  if (!here) return null
  const sites = [...saved, ...own.filter((o) => !saved.some((x) => x.url === o.url))]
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
  return (
    <section className="phone-sites" aria-label="Sites read on this phone">
      <ul className="browse-sites">
        {sites.map((s) => (
          <li key={s.url} className="browse-site-row">
            <button type="button" className="browse-site" onClick={() => onOpen(s)}>
              <span>{s.name}</span>
              <span className="muted">{LANGS.find(([k]) => k === s.lang)?.[1] ?? s.lang}</span>
            </button>
            {own.some((o) => o.url === s.url) && !saved.some((x) => x.url === s.url) && (
              <button type="button" className="browse-pin" aria-label={`Remove ${s.name}`} onClick={() => setOwn(own.filter((x) => x.url !== s.url))}>✕</button>
            )}
          </li>
        ))}
      </ul>
      {tracked.length > 0 && (
        <>
          <h3>Tracked on this phone</h3>
          <ul className="browse-grid" data-testid="phone-tracked">
            {tracked.map((t) => {
              const fresh = newChapters(t, latest[t.url] ?? t.known)
              return (
                <li key={t.url}>
                  <button type="button" className="browse-card" aria-label={t.title} onClick={() => { setTracked(noteSeen(t.url, {})); onOpen(t.site, { url: t.url, title: t.title }) }}>
                    <span className="browse-cover">{t.cover && <img className="source-cover" src={t.cover} alt="" loading="lazy" decoding="async" referrerPolicy="no-referrer" />}</span>
                    <span className="browse-title">{t.title}</span>
                    {fresh > 0 && <span className="muted">{fresh} new</span>}
                  </button>
                  <button type="button" className="browse-pin" aria-label={`Stop tracking ${t.title}`} onClick={() => setTracked(untrack(tracked, t.url))}>✕</button>
                </li>
              )
            })}
          </ul>
          <div className="actions">
            <button type="button" className={buttonClass('secondary')} disabled={checking} onClick={() => void check()}>{checking ? 'Checking…' : 'Check for new chapters'}</button>
          </div>
        </>
      )}
    </section>
  )
}

/** One phone site's list: the phone reads it, the cards show here. */
export function PhoneList({ site, openAt, onBack }: { site: PhoneSite; openAt?: { url: string; title: string }; onBack: () => void }) {
  const [page, setPage] = useState<PhonePage | null>(null)
  const [open, setOpen] = useState<{ url: string; title: string } | null>(openAt ?? null)
  const [typed, setTyped] = useState('')
  useEffect(() => {
    let live = true
    void fetchPhoneList(site.url).then((p) => { if (live) setPage(p) })
    return () => { live = false }
  }, [site.url])
  if (open) return <PhoneSeries url={open.url} name={open.title} site={site} onBack={() => setOpen(null)} />
  return (
    <section className="sources-browse" aria-label="Browse a phone site">
      <div className="browse-head">
        <button type="button" className="browse-back" aria-label="All sites" onClick={onBack}>‹</button>
        <h2>{site.name}</h2>
      </div>
      {page === null && <p className="muted" role="status">Loading the list…</p>}
      {page !== null && page.cards.length === 0 && <p className="muted">No titles found. Open the list address in Grab once, then try again.</p>}
      {page !== null && page.cards.length > 0 && (
        <div className="browse-search" role="search">
          <input type="search" aria-label="Filter these titles" placeholder="Filter these titles" value={typed} onChange={(e) => setTyped(e.target.value)} />
        </div>
      )}
      <ul className="browse-grid" data-testid="phone-browse-results">
        {(page?.cards ?? []).filter((c) => titleMatches(c.title, typed)).map((c) => (
          <li key={c.url}>
            <button type="button" className="browse-card" aria-label={c.title} onClick={() => setOpen({ url: c.url, title: c.title })}>
              <span className="browse-cover">{c.cover && <img className="source-cover" src={c.cover} alt="" loading="lazy" decoding="async" referrerPolicy="no-referrer" />}</span>
              <span className="browse-title">{c.title}</span>
              {c.badge && <span className="muted">{c.badge}</span>}
            </button>
          </li>
        ))}
      </ul>
    </section>
  )
}
