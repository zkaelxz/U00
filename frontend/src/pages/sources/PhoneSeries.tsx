import { useEffect, useState } from 'react'

import { canFetchChapter, canFetchSeries, fetchPhoneSeries, listStep, type PhoneSeries as Series } from '../../phoneList'
import { chapterCount, isTracked, noteSeen, track, untrack, usePhoneTracked } from '../../phoneTracked'
import { PhoneReader } from './PhoneReader'

/** One title on a phone-only site: the phone reads its series page, and its details and chapters show here. */
export function PhoneSeries({ url, name, site, onBack }: { url: string; name: string; site: { name: string; url: string; lang: string }; onBack: () => void }) {
  const lang = site.lang
  const [series, setSeries] = useState<Series | null>(null)
  const [reading, setReading] = useState<number | null>(null)
  const [tracked, setTracked] = usePhoneTracked()
  useEffect(() => {
    let live = true
    void fetchPhoneSeries(url).then((s) => {
      if (!live) return
      setSeries(s)
      // Looking at a tracked series clears its "new" count.
      if (s.chapters.length > 0) setTracked(noteSeen(url, { known: chapterCount(s), title: s.title, cover: s.cover }))
    })
    return () => { live = false }
  }, [url, setTracked])
  const supported = canFetchSeries()
  // Raw Korean, Japanese and Chinese pages are for the PC to translate, not to read as they are.
  const readable = lang === 'en' && canFetchChapter()
  if (series && reading !== null && series.chapters[reading]) {
    const at = reading
    // Sites list chapters either way round, so the direction is read from the numbers in the first and last titles.
    const step = listStep(series.chapters)
    return (
      <PhoneReader
        key={series.chapters[at].url}
        url={series.chapters[at].url}
        title={series.chapters[at].title}
        onBack={() => setReading(null)}
        onNext={step !== 0 && series.chapters[at + step] ? () => setReading(at + step) : undefined}
        onPrev={step !== 0 && series.chapters[at - step] ? () => setReading(at - step) : undefined}
      />
    )
  }
  return (
    <section className="sources-browse" aria-label="Phone title">
      <div className="browse-head">
        <button type="button" className="browse-back" aria-label="Back to the list" onClick={onBack}>‹</button>
        <h2>{series?.title || name}</h2>
        {series !== null && series.chapters.length > 0 && (
          <button
            type="button"
            className="browse-pin"
            aria-pressed={isTracked(tracked, url)}
            aria-label={isTracked(tracked, url) ? 'Stop tracking on this phone' : 'Track on this phone'}
            onClick={() => setTracked(isTracked(tracked, url)
              ? untrack(tracked, url)
              : track(tracked, { url, title: series.title || name, cover: series.cover, site, known: chapterCount(series), lastRead: '' }))}
          >
            {isTracked(tracked, url) ? '♥' : '♡'}
          </button>
        )}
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
            {series.chapters.map((c, i) => (
              <li key={c.url} className="browse-site-row">
                {readable ? (
                  <button type="button" className="browse-site" onClick={() => { setReading(i); if (isTracked(tracked, url)) setTracked(noteSeen(url, { lastRead: c.url })) }}>
                    <span>{c.title}</span>
                    {c.badge && <span className="muted">{c.badge}</span>}
                  </button>
                ) : (
                  <span className="browse-site">
                    <span>{c.title}</span>
                    {c.badge && <span className="muted">{c.badge}</span>}
                  </span>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  )
}
