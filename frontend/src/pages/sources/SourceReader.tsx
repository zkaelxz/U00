/*
 * Reader for one chapter of a source, opened from the series panel without importing it
 * (#/online/<source>/<series>/<chapter>[?page=N]): the comic viewer's page view and view settings over pictures
 * the PC fetches from the site on first use, with the next few pages asked for ahead of the reader.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { Breadcrumbs } from '../../nav/BreadcrumbNav'
import { routeCrumbs } from '../../nav/breadcrumbs'
import { PAGE_NAMES } from '../../nav/navItems'
import { getChapterPages, sourcePageUrl } from '../../api/sources'
import { ButtonLink } from '../../components/Button'
import { ErrorBanner } from '../../components/ErrorBanner'
import { browserStorage } from '../../hooks/usePersistedState'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import type { ComicPageInfo } from '../../types/comic'
import { ComicGoTo, ComicPager, ComicViewControl } from '../comic/ComicControls'
import { ComicPageView, FORBIDDEN_TEXT } from '../comic/ComicPageView'
import { clampPage, spreadDisplayOrder, type ComicPrefs } from '../comic/comicLogic'
import { useAutoScroll } from '../comic/useAutoScroll'
import { useJumpRequest, usePageJump } from '../comic/usePageJump'
import { readerClasses, usePagedReader } from '../comic/usePagedReader'
import { useSpreads } from '../comic/useSpreads'
import { loadMangaPrefs, saveMangaPrefs } from '../manga/mangaLogic'
import '../reader/reader.css'
import '../comic/comic.css'
import '../manga/manga.css'
import { pageFilter, useReaderLook } from '../comic/readerLook'
import { holdsPicture, loadReadList, neighbours, pagesAhead, saveLastRead, sourceReadHref } from './sourceReadLogic'

type Props = { source: string; series: string; chapter: string; page: number | null }

const pageInfos = (count: number): ComicPageInfo[] =>
  Array.from({ length: count }, (_, i) => ({
    id: i + 1, ordinal: i + 1, width: null, height: null, has_rendered: false, has_regions: false, image_version: null,
  }))

export default function SourceReader({ source, series, chapter, page: routePage }: Props) {
  const phone = useMediaQuery('(max-width: 640px)')
  const [count, setCount] = useState<number | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [stored, setStored] = useState<ComicPrefs | null>(null)
  const [picked, setPicked] = useState<number | null>(null)
  const stageRef = useRef<HTMLDivElement>(null)
  const movedRef = useRef(false)
  const markMoved = useCallback(() => {
    movedRef.current = true
  }, [])

  useEffect(() => {
    let live = true
    getChapterPages(source, series, chapter).then((r) => live && setCount(r.page_count), (e: unknown) => live && setError(e))
    return () => {
      live = false
    }
  }, [source, series, chapter])

  const pages = useMemo(() => pageInfos(count ?? 0), [count])
  const total = pages.length
  const prefs = useMemo(() => stored ?? loadMangaPrefs(browserStorage(), source, series), [stored, source, series])
  const scroller = useAutoScroll(prefs.mode === 'vertical' || prefs.mode === 'webtoon')
  const { look, setLook } = useReaderLook(phone)
  const start = total ? clampPage(routePage ?? 1, total) : null
  const current = picked ?? start
  const { activeJump, requestJump } = useJumpRequest(start)
  useEffect(() => {
    if (current !== null) saveLastRead(browserStorage(), source, series, { chapter, page: current })
  }, [source, series, chapter, current])
  const { prev, next, title } = useMemo(() => neighbours(loadReadList(browserStorage(), source, series), chapter), [source, series, chapter])

  const setPrefs = (nextPrefs: ComicPrefs) => {
    if (nextPrefs.mode !== prefs.mode && current !== null) requestJump(current)
    setStored(nextPrefs)
    saveMangaPrefs(browserStorage(), source, series, nextPrefs)
  }

  const go = useCallback(
    (n: number, fromScroll = false) => {
      if (!total) return
      const target = clampPage(n, total)
      if (!fromScroll) {
        requestJump(target)
        markMoved()
      }
      setPicked(target)
    },
    [total, requestJump, markMoved],
  )

  const srcFor = useCallback((p: ComicPageInfo) => sourcePageUrl(source, series, chapter, p.id - 1), [source, series, chapter])
  const allPages = useMemo(() => pages.map((_, i) => i + 1), [pages])
  const { spreads, spread, label: spreadCounter, pagerLabel } = useSpreads(prefs, allPages, pages, current)
  const { paged, rtl, chrome, forbidden, figureRef, onProblem, figures } = usePagedReader({ stageRef, pages, prefs, current, count: total, go, srcFor, spreads })

  usePageJump({
    activeJump, current, vertical: prefs.mode === 'vertical' || prefs.mode === 'webtoon', pages, figures, stageRef,
    onVisible: (n) => go(n, true),
    canObserve: () => movedRef.current,
  })

  // The PC fetches a page only when asked, at the site's pace, so asking a few pages early keeps the reader from waiting.
  const asked = useRef(new Set<string>())
  useEffect(() => {
    if (current === null) return
    for (const n of pagesAhead(current, total)) {
      const url = sourcePageUrl(source, series, chapter, n - 1)
      if (asked.current.has(url)) continue
      asked.current.add(url)
      new Image().src = url
    }
  }, [current, total, source, series, chapter])

  const label = current !== null && total ? spreadCounter(total) : ''
  const currentPage = current !== null ? pages[current - 1] : undefined
  const view = (
    <ComicViewControl prefs={prefs} autoScroll={{ speed: scroller.speed, onChange: scroller.setSpeed }} onChange={setPrefs} canTypeset={false} phone={phone} look={look} onLook={setLook}>
      {phone && current !== null && total > 1 && <ComicGoTo count={total} onGo={go} />}
    </ComicViewControl>
  )
  const back = '#/sources'

  // Streamed pages carry no size, so each reserves a soft block until its picture arrives and the page below doesn't jump.
  const chapterNav = (prev || next) && (
    <nav className="source-between" aria-label="Chapters">
      <p className="muted">End of {title}</p>
      {next && <ButtonLink variant="primary" href={sourceReadHref(source, series, next.id, 1)}>Continue to {next.title || 'the next chapter'}</ButtonLink>}
      {prev && <ButtonLink href={sourceReadHref(source, series, prev.id, 1)}>Previous chapter</ButtonLink>}
    </nav>
  )

  const shownPages: [ComicPageInfo, number][] = paged
    ? spread
      ? spreadDisplayOrder(spread, rtl).flatMap((n): [ComicPageInfo, number][] => (pages[n - 1] ? [[pages[n - 1], n]] : []))
      : currentPage && current !== null ? [[currentPage, current]] : []
    : pages.map((p, i) => [p, i + 1])

  return (
    <div className={`${readerClasses(phone, chrome, prefs.mode)} source-reader`}>
      {phone ? (
        <header className="reader-phone-head comic-head">
          <a href={back} className="reader-back" aria-label={`Back to ${PAGE_NAMES.online}`}>‹</a>
          <h1 className="reader-title">{title}</h1>
          {label && <span className="comic-count" data-testid="comic-page-label">{label}</span>}
          {view}
        </header>
      ) : (
        <div className="comic-top comic-head">
          <h1 className="visually-hidden">{title}</h1>
          <Breadcrumbs crumbs={routeCrumbs({ name: 'source-read', source, series, chapter, page: null }, { title })} />
          {current !== null && total > 0 ? (
            <ComicPager page={current} count={total} rtl={rtl} onGo={go} label={pagerLabel(total)} />
          ) : (
            count === null && !error && <ComicPager page={1} count={1} rtl={rtl} onGo={go} loading />
          )}
          {view}
        </div>
      )}

      {forbidden && (
        <div className="banner error-banner" role="alert" data-testid="comic-forbidden">
          <strong>{FORBIDDEN_TEXT}</strong>
        </div>
      )}
      <ErrorBanner error={error} describe={{ serverText: true }} />

      {current === null ? (
        !error && <p className="muted" role="status">Opening the chapter…</p>
      ) : (
        <div className="comic-body">
          <div ref={stageRef} className={`comic-stage comic-stage-${prefs.mode}`} data-testid="comic-stage" style={{ filter: pageFilter(look) }}>
            <div className="comic-zoom-layer">
              {shownPages.map(([p, n]) => (
                <ComicPageView
                  key={`${p.id}:${paged ? 'p' : 'v'}`}
                  page={p}
                  number={n}
                  count={total}
                  src={srcFor(p)}
                  fit={prefs.fit}
                  eager={paged || Math.abs(n - current) <= 1}
                  mounted={paged || holdsPicture(n, current)}
                  regions={null}
                  boxText={false}
                  onProblem={onProblem}
                  retryBusy
                  figureRef={figureRef(n)}
                />
              ))}
            </div>
          </div>
        </div>
      )}
      {(!paged || current === total) && chapterNav}

      {phone && current !== null && total > 0 && (
        <div className="reader-bottom comic-bottom">
          <ComicPager page={current} count={total} rtl={rtl} onGo={go} compact />
        </div>
      )}
    </div>
  )
}
