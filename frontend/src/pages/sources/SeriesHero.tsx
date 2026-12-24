import { useEffect, useRef } from 'react'

import { PAGE_NAMES } from '../../nav/navItems'
import { ButtonLink } from '../../components/Button'
import { buttonClass } from '../../components/uiClasses'
import { routeHref } from '../../router'
import type { OpenSeries, SourceSummary, TrackedSeries } from '../../types/sources'
import { isEnglishSource } from '../following/followingModel'
import { browserStorage } from '../../hooks/usePersistedState'
import { SearchCover } from './SearchCover'
import { canReadInApp, loadLastRead, sourceReadHref } from './sourceReadLogic'
import { TrackButton } from './TrackSheet'
import { useAddToLibrary, type SeriesAbout } from './useAddToLibrary'

type Chapters = { chapter_id: string; title: string }[]

/**
 * Where reading this series starts: Resume at this browser's place, or Start at the first chapter (the sites the app
 * reads in place list oldest first). Null when the app can't read the site in place.
 */
function readTarget(open: OpenSeries, chapters: Chapters): { href: string; label: string; resume: boolean } | null {
  const first = chapters[0]
  if (!canReadInApp(open.source) || !first) return null
  // Only a place in a chapter this list still has counts, so a stale one falls back to Start.
  const last = loadLastRead(browserStorage(), open.source, open.series_id)
  const lastChapter = last ? chapters.find((c) => c.chapter_id === last.chapter) : undefined
  if (last && lastChapter) {
    return { href: sourceReadHref(open.source, open.series_id, last.chapter, last.page), label: `Resume · ${lastChapter.title || lastChapter.chapter_id}, page ${last.page}`, resume: true }
  }
  return { href: sourceReadHref(open.source, open.series_id, first.chapter_id), label: 'Start reading', resume: false }
}

/**
 * The top of an open series: its cover, then the actions. With `readHere` (a wide screen) reading starts from here
 * and Track or Add to Library steps down to secondary; elsewhere the floating ReadFab does the reading.
 * `onReadInView` hears whether that Start/Resume is on screen, so the ReadFab can take over once it scrolls away.
 * A series on an English site is read in place and only tracked, so its Track sits here; `canTrack` says the viewer
 * may track it now (not yet tracked, and holding the import right).
 */
export function SeriesHero({ open, title, siteUrl, sourceInfo, about, chapters = [], readHere = false, onReadInView, tracked = false, canTrack = false, onTracked }: {
  open: OpenSeries
  title: string
  siteUrl: string | null
  sourceInfo: SourceSummary | null | undefined
  about?: SeriesAbout
  chapters?: Chapters
  readHere?: boolean
  onReadInView?: (inView: boolean) => void
  tracked?: boolean
  canTrack?: boolean
  onTracked?: (list: TrackedSeries[]) => void
}) {
  const library = useAddToLibrary(sourceInfo ? [sourceInfo] : [])
  const entry = { source: open.source, series_id: open.series_id, url: siteUrl ?? '' }
  const st = library.stateOf(entry)
  const add = library.action(entry, title)
  const read = readHere ? readTarget(open, chapters) : null
  const english = isEnglishSource(sourceInfo ?? undefined)
  const addable = !english && !!add && st.dramaId == null && !st.followed
  const readRef = useRef<HTMLAnchorElement>(null)
  const hasRead = !!read
  useEffect(() => {
    const el = readRef.current
    if (!onReadInView) return
    // Without an observer (or a button) nothing says the top is on screen, so the ReadFab stays.
    if (!hasRead || !el || typeof IntersectionObserver === 'undefined') {
      onReadInView(false)
      return
    }
    const io = new IntersectionObserver((entries) => onReadInView(entries.some((e) => e.isIntersecting)))
    io.observe(el)
    return () => {
      io.disconnect()
      onReadInView(false)
    }
  }, [hasRead, onReadInView])
  return (
    <div className="series-hero">
      <SearchCover entry={{ ...entry, cover_url: '' }} />
      <div className="series-hero-actions">
        {read && (
          <a ref={readRef} className={buttonClass('primary')} href={read.href} aria-label={read.label}>
            <span aria-hidden="true">▶</span> {read.resume ? 'Resume' : 'Start'}
          </a>
        )}
        {english && tracked && (
          <ButtonLink variant="secondary" href={routeHref({ name: 'following' })}>In {PAGE_NAMES.tracked}: Open</ButtonLink>
        )}
        {english && !tracked && canTrack && onTracked && (
          <TrackButton
            source={open.source} seriesId={open.series_id} dramaId={null} title={title} primary={!read}
            saveable={!!sourceInfo?.supports.get_pages} onTracked={onTracked}
          />
        )}
        {!english && add && (addable ? (
          <button type="button" className={buttonClass(read ? 'secondary' : 'primary')} disabled={st.busy} onClick={() => library.add(entry, title, about)}>
            {st.adding ? 'Adding…' : `♡ Add to ${st.target}`}
          </button>
        ) : add)}
        {addable && st.target === PAGE_NAMES.library && (
          <p className="muted series-hero-why">{PAGE_NAMES.library} keeps the pages and keeps names consistent across chapters.</p>
        )}
      </div>
    </div>
  )
}

/**
 * A floating play button at the bottom right, like Mihon's: Resume at this browser's place, or Start at the first chapter
 * (the sites the app reads in place list oldest first). It steps aside while the Import bar shows, so it never sits over it.
 */
export function ReadFab({ open, chapters, hidden }: {
  open: OpenSeries
  chapters: Chapters
  hidden: boolean
}) {
  const target = hidden ? null : readTarget(open, chapters)
  if (!target) return null
  return (
    <a className="read-fab" href={target.href} aria-label={target.label}>
      <span aria-hidden="true">▶</span> {target.resume ? 'Resume' : 'Start'}
    </a>
  )
}
