import { useEffect, useState } from 'react'

import { canFetchChapter, canFetchSeries, fetchPhoneSeries, listStep, type PhoneSeries as Series } from '../../phoneList'
import { chapterCount, isTracked, noteSeen, track, untrack, usePhoneTracked } from '../../phoneTracked'
import { isRead, loadReads, recordOpen, recordRead, resumeTarget } from '../../phoneReads'
import { PhoneReader } from './PhoneReader'
import './phone-reader.css'

/** Passed as `openChapter` to open the chapter Resume would. */
export const RESUME = '#resume'

/** One title on a phone-only site: the phone reads its series page, and its details and chapters show here. */
export function PhoneSeries({ url, name, site, onBack, openChapter }: { url: string; name: string; site: { name: string; url: string; lang: string }; onBack: () => void; openChapter?: string }) {
  const lang = site.lang
  const [series, setSeries] = useState<Series | null>(null)
  const [reading, setReading] = useState<number | null>(null)
  const [tracked, setTracked] = usePhoneTracked()
  const [reads, setReads] = useState(loadReads)
  const mine = reads[url]
  useEffect(() => {
    let live = true
    void fetchPhoneSeries(url).then((s) => {
      if (!live) return
      setSeries(s)
      // A hand-off from History or a Continue button opens that chapter as soon as the list is known.
      const resume = openChapter === RESUME ? resumeTarget(s.chapters, listStep(s.chapters), loadReads()[url]) : null
      const at = resume ? resume.index : openChapter ? s.chapters.findIndex((c) => c.url === openChapter) : -1
      if (at >= 0) {
        setReads(recordOpen(url, s.chapters[at].url))
        setReading(at)
      }
      // Looking at a tracked series clears its "new" count.
      if (s.chapters.length > 0) setTracked(noteSeen(url, { known: chapterCount(s), title: s.title, cover: s.cover }))
    })
    return () => { live = false }
  }, [url, setTracked, openChapter])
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
        onRead={() => setReads(recordRead(url, series.chapters[at].url))}
        onNext={step !== 0 && series.chapters[at + step] ? () => { setReads(recordOpen(url, series.chapters[at + step].url)); setReading(at + step) } : undefined}
        onPrev={step !== 0 && series.chapters[at - step] ? () => setReading(at - step) : undefined}
      />
    )
  }
  const resume = series ? resumeTarget(series.chapters, listStep(series.chapters), mine) : null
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
                  <button type="button" className={`browse-site${isRead(mine, c.url) ? ' chapter-read' : ''}`} onClick={() => { setReads(recordOpen(url, c.url)); setReading(i); if (isTracked(tracked, url)) setTracked(noteSeen(url, { lastRead: c.url })) }}>
                    <span>{c.title}{isRead(mine, c.url) && <span className="muted"> ✓ read</span>}</span>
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
          {readable && resume !== null && (
            <button type="button" className="phone-resume" onClick={() => { setReads(recordOpen(url, series.chapters[resume.index].url)); setReading(resume.index); if (isTracked(tracked, url)) setTracked(noteSeen(url, { lastRead: series.chapters[resume.index].url })) }}>
              ▶ {resume.fresh ? 'Start' : 'Resume'}
            </button>
          )}
        </>
      )}
    </section>
  )
}
