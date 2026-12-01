import { useEffect, useState } from 'react'

import { canFetchSeries, fetchPhoneSeries, type PhoneSeries as Series } from '../../phoneList'

/** One title on a phone-only site: the phone reads its series page, and its details and chapters show here. */
export function PhoneSeries({ url, name, onBack }: { url: string; name: string; onBack: () => void }) {
  const [series, setSeries] = useState<Series | null>(null)
  useEffect(() => {
    let live = true
    void fetchPhoneSeries(url).then((s) => { if (live) setSeries(s) })
    return () => { live = false }
  }, [url])
  const supported = canFetchSeries()
  return (
    <section className="sources-browse" aria-label="Phone title">
      <div className="browse-head">
        <button type="button" className="browse-back" aria-label="Back to the list" onClick={onBack}>‹</button>
        <h2>{series?.title || name}</h2>
      </div>
      {!supported && <p className="muted">Update the app to open titles from this list.</p>}
      {supported && series === null && <p className="muted" role="status">Loading the chapters…</p>}
      {series !== null && series.chapters.length === 0 && <p className="muted">No chapters found. Open the title in Grab once, then try again.</p>}
      {series !== null && series.chapters.length > 0 && (
        <>
          <p className="muted">
            {series.total > series.chapters.length ? `${series.chapters.length} of ${series.total} chapters` : `${series.chapters.length} chapters`}
          </p>
          <ul className="browse-sites" data-testid="phone-chapters">
            {series.chapters.map((c) => (
              <li key={c.url} className="browse-site-row">
                <span className="browse-site">
                  <span>{c.title}</span>
                  {c.badge && <span className="muted">{c.badge}</span>}
                </span>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  )
}
