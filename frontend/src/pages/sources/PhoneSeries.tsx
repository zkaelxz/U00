import { useEffect, useRef, useState } from 'react'

import { canFetchChapter, canFetchSeries, fetchPhoneSeries, listStep, type PhoneSeries as Series } from '../../phoneList'
import { chapterCount, isTracked, noteGone, noteSeen, track, untrack, usePhoneTracked } from '../../phoneTracked'
import { applyChapterView, DEFAULT_CHAPTER_VIEW, type ChapterView } from '../../phoneChapters'
import { chaptersBefore, isMarked, isRead, loadReads, recordOpen, recordRead, resumeTarget, setRead, toggleMark, type SeriesInfo } from '../../phoneReads'
import { readCachedSeries, writeCachedSeries } from '../../phoneSeriesCache'
import { syncPhone } from '../../phoneSync'
import { usePersistedState } from '../../hooks/usePersistedState'
import { Sheet } from '../../components/Sheet'
import { buttonClass } from '../../components/uiClasses'
import { PhoneMoveButton, PhoneMoved } from './PhoneMove'
import { PhoneReader } from './PhoneReader'
import './phone-reader.css'

/** Passed as `openChapter` to open the chapter Resume would. */
export const RESUME = '#resume'

/** What History needs to reopen this series later. */
const seriesInfo = (s: Series, name: string, site: SeriesInfo['site'], chapter: string): SeriesInfo => ({ title: s.title || name, cover: s.cover, site, chapter })

/** One title on a phone-only site: the phone reads its series page, and its details and chapters show here. */
export function PhoneSeries({ url, name, site, onBack, openChapter }: { url: string; name: string; site: { name: string; url: string; lang: string }; onBack: () => void; openChapter?: string }) {
  const lang = site.lang
  // The effect below must not refetch just because a parent passed a new object for the same title.
  const meta = useRef({ name, site })
  useEffect(() => { meta.current = { name, site } })
  const [series, setSeries] = useState<Series | null>(null)
  // The chapter's link, not its place in the list: the refreshed list can have new chapters above it.
  const [reading, setReading] = useState<string | null>(null)
  const { tracked, change, reload } = usePhoneTracked()
  const [reads, setReads] = useState(loadReads)
  const mine = reads[url]
  const [view, setView] = usePersistedState<ChapterView>('phone.chapterView', DEFAULT_CHAPTER_VIEW)
  const [filtering, setFiltering] = useState(false)
  // By address, because the fresh list can arrive while the menu is open and move every chapter.
  const [menuFor, setMenuFor] = useState<string | null>(null)
  const infoFor = (s: Series, chapter: string) => seriesInfo(s, name, site, chapter)
  const [stale, setStale] = useState(false)
  // Set once the hand-off chapter has opened or the reader picked one, so a late list opens nothing over it.
  const chosen = useRef(false)
  useEffect(() => {
    let live = true
    chosen.current = false
    // The kept list may lack the hand-off chapter, or have nothing left to read: the fresh one is tried too.
    const arrive = (s: Series) => {
      const resume = openChapter === RESUME ? resumeTarget(s.chapters, listStep(s.chapters), loadReads()[url]) : null
      const at = resume ? resume.index : openChapter ? s.chapters.findIndex((c) => c.url === openChapter) : -1
      if (at >= 0 && !chosen.current) {
        chosen.current = true
        setReads(recordOpen(url, s.chapters[at].url, Date.now(), seriesInfo(s, meta.current.name, meta.current.site, s.chapters[at].url)))
        setReading(s.chapters[at].url)
      }
      const now = Date.now()
      if (s.chapters.length > 0) change((l) => noteSeen(l, url, { known: chapterCount(s), title: s.title, cover: s.cover }, now))
    }
    let shownKept = false
    void readCachedSeries(url).then((kept) => {
      if (!live || !kept || kept.series.chapters.length === 0) return
      shownKept = true
      setSeries((now) => now ?? kept.series)
      arrive(kept.series)
    })
    void fetchPhoneSeries(url).then((s) => {
      if (!live) return
      if (s.chapters.length === 0 && shownKept) { setStale(true); return }
      setStale(false)
      setSeries(s)
      arrive(s)
      void writeCachedSeries(url, s)
    })
    return () => { live = false }
  }, [url, change, openChapter])
  // Browse and Recently read open this page too, and only Following syncs by itself.
  useEffect(() => () => { void syncPhone() }, [])
  const open = (i: number) => {
    if (!series) return
    chosen.current = true
    setReads(recordOpen(url, series.chapters[i].url, Date.now(), infoFor(series, series.chapters[i].url)))
    setReading(series.chapters[i].url)
    const now = Date.now()
    if (isTracked(tracked, url)) change((l) => noteSeen(l, url, { lastRead: series.chapters[i].url }, now))
  }
  const supported = canFetchSeries()
  // Raw Korean, Japanese and Chinese pages are for the PC to translate, not to read as they are.
  const readable = lang === 'en' && canFetchChapter()
  const at = series && reading !== null ? series.chapters.findIndex((c) => c.url === reading) : -1
  if (series && at >= 0) {
    // Sites list chapters either way round, so the direction is read from the numbers in the first and last titles.
    const step = listStep(series.chapters)
    return (
      <PhoneReader
        key={series.chapters[at].url}
        url={series.chapters[at].url}
        title={series.chapters[at].title}
        onBack={() => setReading(null)}
        onRead={() => setReads(recordRead(url, series.chapters[at].url))}
        onNext={step !== 0 && series.chapters[at + step] ? () => { setReads(recordOpen(url, series.chapters[at + step].url, Date.now(), infoFor(series, series.chapters[at + step].url))); setReading(series.chapters[at + step].url) } : undefined}
        onPrev={step !== 0 && series.chapters[at - step] ? () => setReading(series.chapters[at - step].url) : undefined}
      />
    )
  }
  const readStores = () => {
    reload()
    setReads(loadReads())
  }
  const target = { url, title: series?.title || name, cover: series?.cover ?? '', site, known: series ? chapterCount(series) : 0 }
  const listed = series !== null && series.chapters.length > 0
  const shown = series ? applyChapterView(series.chapters, mine, view) : []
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
            aria-label={isTracked(tracked, url) ? 'Untrack on this phone' : 'Track on this phone'}
            onClick={() => {
              const now = Date.now()
              if (isTracked(tracked, url)) {
                noteGone(url, now)
                change((l) => untrack(l, url))
              } else change((l) => track(l, { url, title: series.title || name, cover: series.cover, site, known: chapterCount(series), lastRead: '' }, now))
            }}
          >
            {isTracked(tracked, url) ? '♥' : '♡'}
          </button>
        )}
      </div>
      <PhoneMoved url={url} reads={reads} onUndone={readStores} />
      {!supported && <p className="muted">Update the app to open titles from this list.</p>}
      {supported && series === null && <p className="muted" role="status">Loading the chapters…</p>}
      {stale && series !== null && <p className="muted" role="status">Could not refresh. Showing the saved list.</p>}
      {series !== null && series.chapters.length === 0 && <p className="muted">No chapters found. Open the title in Grab once, then try again.</p>}
      {listed && (
        <p className="muted">
          {series.total > series.chapters.length ? `${series.chapters.length} of ${series.total} chapters` : `${series.chapters.length} chapters`}
        </p>
      )}
      {(listed || isTracked(tracked, url)) && (
        <div className="actions">
          {listed && <button type="button" className={buttonClass('secondary', 'sm')} aria-label="Filter and sort chapters" aria-pressed={view.onlyUnread || view.onlyMarked || view.flip} onClick={() => setFiltering(true)}>☰ Chapters</button>}
          <PhoneMoveButton target={target} chapters={series?.chapters ?? []} tracked={tracked} onMoved={readStores} />
        </div>
      )}
      {listed && (
        <>
          {shown.length === 0 && <p className="muted" data-testid="phone-no-chapters">No chapters match the filter.</p>}
          <ul className="browse-sites" data-testid="phone-chapters">
            {shown.map(({ chapter: c, index: i }) => (
              <li key={c.url} className="browse-site-row">
                {readable ? (
                  <>
                    <button type="button" className={`browse-site${isRead(mine, c.url) ? ' chapter-read' : ''}`} onClick={() => open(i)} onContextMenu={(e) => { e.preventDefault(); setMenuFor(c.url) }}>
                      <span>{isMarked(mine, c.url) && <span aria-label="Bookmarked">★ </span>}{c.title}{isRead(mine, c.url) && <span className="muted"> ✓ read</span>}</span>
                      {c.badge && <span className="muted">{c.badge}</span>}
                    </button>
                    <button type="button" className="chapter-more" aria-label={`More for ${c.title}`} onClick={() => setMenuFor(c.url)}>⋯</button>
                  </>
                ) : (
                  <span className="browse-site">
                    <span>{c.title}</span>
                    {c.badge && <span className="muted">{c.badge}</span>}
                  </span>
                )}
              </li>
            ))}
          </ul>
          <Sheet open={filtering} title="Chapters" onClose={() => setFiltering(false)}>
            <label className="check"><input type="checkbox" checked={view.onlyUnread} onChange={(e) => setView({ ...view, onlyUnread: e.target.checked })} /> Unread</label>
            <label className="check"><input type="checkbox" checked={view.onlyMarked} onChange={(e) => setView({ ...view, onlyMarked: e.target.checked })} /> Bookmarked</label>
            <label className="check"><input type="checkbox" checked={view.flip} onChange={(e) => setView({ ...view, flip: e.target.checked })} /> Turn the order around</label>
          </Sheet>
          <Sheet open={menuFor !== null} title={series.chapters.find((c) => c.url === menuFor)?.title ?? 'Chapter'} onClose={() => setMenuFor(null)}>
            {(() => {
              const at = series.chapters.findIndex((c) => c.url === menuFor)
              if (at < 0) return null
              const c = series.chapters[at]
              const done = (next: typeof reads) => { setReads(next); setMenuFor(null) }
              return (
                <div className="chapter-menu">
                  <button type="button" className="following-sort-row" onClick={() => done(setRead(url, [c.url], !isRead(mine, c.url)))}>{isRead(mine, c.url) ? 'Mark as unread' : 'Mark as read'}</button>
                  <button type="button" className="following-sort-row" onClick={() => done(toggleMark(url, c.url))}>{isMarked(mine, c.url) ? 'Remove bookmark' : 'Bookmark'}</button>
                  <button type="button" className="following-sort-row" onClick={() => done(setRead(url, chaptersBefore(series.chapters, at, listStep(series.chapters)), true))}>Mark previous as read</button>
                </div>
              )
            })()}
          </Sheet>
          {readable && resume !== null && (
            <button type="button" className="phone-resume" onClick={() => { open(resume.index) }}>
              ▶ {resume.fresh ? 'Start' : 'Resume'}
            </button>
          )}
        </>
      )}
    </section>
  )
}
