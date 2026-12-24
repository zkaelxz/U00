import { useEffect, useRef, useState } from 'react'

import { canFetchChapter, fetchPhoneChapter, phonePagePath, type PhoneChapterPages } from '../../phoneList'

/** One chapter of an English phone site, read here and saved nowhere: the phone finds the pictures and serves each by number. */
export function PhoneReader({ url, title, onBack, onNext, onPrev, onRead }: {
  url: string
  title: string
  onBack: () => void
  onNext?: () => void
  onPrev?: () => void
  /** Called once, when the end of the chapter has been reached (or Next was tapped). */
  onRead?: () => void
}) {
  const [pages, setPages] = useState<PhoneChapterPages | null>(null)
  useEffect(() => {
    let live = true
    void fetchPhoneChapter(url).then((p) => { if (live) setPages(p) })
    return () => { live = false }
  }, [url])
  const supported = canFetchChapter()
  const end = useRef<HTMLDivElement>(null)
  const told = useRef(false)
  const finish = () => {
    if (told.current) return
    told.current = true
    onRead?.()
  }
  const [lastLoaded, setLastLoaded] = useState(false)
  // Reaching the bottom is what counts as read, as in a comic reader; a phone without observers counts it on Next.
  // Not before the last picture is there: until then the end can be on screen with nothing read.
  const ready = pages !== null && lastLoaded
  useEffect(() => {
    if (!ready || !end.current || typeof IntersectionObserver === 'undefined') return
    const seen = new IntersectionObserver((hits) => { if (hits.some((h) => h.isIntersecting)) finish() })
    seen.observe(end.current)
    return () => seen.disconnect()
    // finish only reads refs and the latest onRead
    // oxlint-disable-next-line react-hooks/exhaustive-deps
  }, [ready, url])
  return (
    <section className="sources-browse" aria-label="Phone reader">
      <div className="browse-head">
        <button type="button" className="browse-back" aria-label="Back to the chapters" onClick={onBack}>‹</button>
        <h2>{title}</h2>
      </div>
      {!supported && <p className="muted">Update the app to read chapters here.</p>}
      {supported && pages === null && <p className="muted" role="status">Finding the pictures…</p>}
      {pages !== null && pages.count === 0 && <p className="muted">No pictures found. Open the chapter in Grab once, then try again.</p>}
      {pages !== null && pages.count > 0 && (
        <div data-testid="phone-pages">
          {Array.from({ length: pages.count }, (_, n) => (
            <img key={n} src={phonePagePath(pages.id, n)} alt={`Page ${n + 1}`} loading="lazy" decoding="async" className="phone-page" onLoad={n === pages.count - 1 ? () => setLastLoaded(true) : undefined} />
          ))}
          <div ref={end} data-testid="phone-end" aria-hidden="true" />
          {!pages.complete && <p className="muted">The phone may not have found every page of this chapter.</p>}
        </div>
      )}
      {(onPrev || onNext) && (
        <div className="actions">
          {onPrev && <button type="button" onClick={onPrev}>Previous chapter</button>}
          {onNext && <button type="button" onClick={() => { finish(); onNext() }}>Next chapter</button>}
        </div>
      )}
    </section>
  )
}
