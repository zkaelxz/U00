import { useEffect, useState } from 'react'

import { listPhoneSites } from '../../api/phoneSites'
import { usePersistedState } from '../../hooks/usePersistedState'
import { canFetchList, fetchPhoneList, phoneLists, titleMatches, type PhonePage } from '../../phoneList'
import '../libraryNav/library-segment.css'
import { PhoneSeries } from './PhoneSeries'

/** A site only the phone's own web view can read: saved once on the PC (Sources settings, "Phone sites"), or kept from before on this phone only. */
export type PhoneSite = { name: string; url: string; lang: string; popular_url?: string; latest_url?: string }

const LANGS: [string, string][] = [['en', 'English'], ['ko', 'Korean'], ['ja', 'Japanese'], ['zh', 'Chinese']]

/** The phone-only sites, listed right under the other sites in "Browse a site". Nothing shows outside the app. */
export function PhoneSites({ onOpen }: { onOpen: (s: PhoneSite) => void }) {
  // Sites an older version of this page saved on this phone still show; adding one now happens on the PC.
  const [own, setOwn] = usePersistedState<PhoneSite[]>('browse.phoneSites', [])
  const [saved, setSaved] = useState<PhoneSite[]>([])
  const here = canFetchList()
  useEffect(() => {
    // A server without the list (an older PC) answers an error: the phone then shows only its own.
    if (here) void listPhoneSites().then((rows) => setSaved(rows.filter((r, i) => rows.findIndex((x) => x.url === r.url) === i).map(({ name, url, lang, popular_url, latest_url }) => ({ name, url, lang, popular_url, latest_url }))), () => undefined)
  }, [here])
  if (!here) return null
  const sites = [...saved, ...own.filter((o) => !saved.some((x) => x.url === o.url))]
  return (
    <section className="phone-sites" aria-label="Sites read on this phone">
      <ul className="browse-sites">
        {sites.map((s) => (
          <li key={s.url} className="browse-site-row">
            <button type="button" className="browse-site" onClick={() => onOpen(s)}>
              <span>{s.name}</span>
              <span className="muted">{LANGS.find(([k]) => k === s.lang)?.[1] ?? s.lang} · Phone site</span>
            </button>
            {own.some((o) => o.url === s.url) && !saved.some((x) => x.url === s.url) && (
              <button type="button" className="browse-pin" aria-label={`Remove ${s.name}`} onClick={() => setOwn(own.filter((x) => x.url !== s.url))}>✕</button>
            )}
          </li>
        ))}
      </ul>
    </section>
  )
}

/** One phone site's list: the phone reads it, the cards show here. */
export function PhoneList({ site, onBack }: { site: PhoneSite; onBack: () => void }) {
  const [loaded, setLoaded] = useState<{ url: string; page: PhonePage } | null>(null)
  const [open, setOpen] = useState<{ url: string; title: string } | null>(null)
  const [typed, setTyped] = useState('')
  const lists = phoneLists(site)
  const [tab, setTab] = useState(0)
  const listUrl = lists[Math.min(tab, lists.length - 1)]?.[1] ?? site.url
  useEffect(() => {
    let live = true
    void fetchPhoneList(listUrl).then((p) => { if (live) setLoaded({ url: listUrl, page: p }) })
    return () => { live = false }
  }, [listUrl])
  // Switching lists shows the loading line again until the other list has come in.
  const page = loaded?.url === listUrl ? loaded.page : null
  if (open) return <PhoneSeries url={open.url} name={open.title} site={site} onBack={() => setOpen(null)} />
  return (
    <section className="sources-browse" aria-label="Browse a phone site">
      <div className="browse-head">
        <button type="button" className="browse-back" aria-label="All sites" onClick={onBack}>‹</button>
        <h2>{site.name}</h2>
      </div>
      {lists.length > 1 && (
        <nav className="segmented library-segment" aria-label="Lists">
          {lists.map(([label], i) => (
            <button key={label} type="button" className={i === tab ? 'on' : undefined} aria-pressed={i === tab} onClick={() => setTab(i)}>{label}</button>
          ))}
        </nav>
      )}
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
