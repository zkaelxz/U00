import { useEffect, useState } from 'react'

import { canFetchChapter, fetchPhoneChapter, phonePagePath, type PhoneChapterPages } from '../../phoneList'

/** One chapter of an English phone site, read here and saved nowhere: the phone finds the pictures and serves each by number. */
export function PhoneReader({ url, title, onBack, onNext, onPrev }: {
  url: string
  title: string
  onBack: () => void
  onNext?: () => void
  onPrev?: () => void
}) {
  const [pages, setPages] = useState<PhoneChapterPages | null>(null)
  useEffect(() => {
    let live = true
    void fetchPhoneChapter(url).then((p) => { if (live) setPages(p) })
    return () => { live = false }
  }, [url])
  const supported = canFetchChapter()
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
            <img key={n} src={phonePagePath(pages.id, n)} alt={`Page ${n + 1}`} loading="lazy" decoding="async" style={{ display: 'block', width: '100%', height: 'auto' }} />
          ))}
          {!pages.complete && <p className="muted">The phone may not have found every page of this chapter.</p>}
        </div>
      )}
      {(onPrev || onNext) && (
        <div className="actions">
          {onPrev && <button type="button" onClick={onPrev}>Previous chapter</button>}
          {onNext && <button type="button" onClick={onNext}>Next chapter</button>}
        </div>
      )}
    </section>
  )
}
