/*
 * Comic viewer (#/comic/<id>[?page=N]) for manga, manhua and manhwa pages.
 * Vertical scroll (manhua/manhwa default) or one page at a time (manga
 * default, right to left). Fit, pinch/double-tap zoom, lazy images with the
 * next pages preloaded, keys and tap thirds, a page scrubber, the typeset
 * image and the text boxes (a side panel on desktop, a bottom Sheet on
 * phones). Without ?page it resumes at the saved page; progress is saved a
 * second after the page changes, and with ?page (an old tab, a link) only
 * once the reader has moved on from it. Server text is rendered as text only.
 * "Translate" opens the Scanlate panel (comic/ScanlatePanel.tsx: upload,
 * translate, redo, export); it is shown at once when there are no pages.
 */
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { Breadcrumbs } from '../nav/BreadcrumbNav'
import { routeCrumbs } from '../nav/breadcrumbs'
import { api, keepaliveFetch } from '../api/client'
import { comicApi, comicImageUrl } from '../api/comic'
import { RetryBanner } from '../components/RetryBanner'
import { Sheet } from '../components/Sheet'
import { buttonClass } from '../components/uiClasses'
import { SourceLink } from '../components/ExternalLink'
import { useJob } from '../hooks/useJob'
import { useDelayedSave } from '../hooks/useDelayedSave'
import { useHolds } from '../hooks/useHolds'
import { useMediaQuery } from '../hooks/useMediaQuery'
import { accountKnown, sendWhenKnown } from '../hooks/useSession'
import { claimDrafts } from '../hooks/useStageDraft'
import { routeHref } from '../router'
import { jobFailed } from '../types/jobs'
import type { ComicPageInfo, ComicPagesResponse } from '../types/comic'
import { AddComicButtons } from './comic/AddComicButtons'
import { ChapterBar } from './comic/ChapterBar'
import {
  chapterIndex,
  chapterLabel,
  chapterStart,
  loadChapterPrefs,
  saveChapterPrefs,
  scopeCounts,
  snapToVisible,
  visibleOrdinals,
  type ChapterPrefs,
  finishedChapter,
} from './comic/chapterLogic'
import { useChapterMarks } from './comic/useChapterMarks'
import { useAutoScroll } from './comic/useAutoScroll'
import { adStripsFor, storyPictures } from './comic/adStrips'
import { ComicGoTo, ComicPager, ComicPhoneSettings, ComicViewControl } from './comic/ComicControls'
import { ComicToggles } from './comic/ComicToggles'
import { PageTextSheet, PhoneBottomBar, PhoneMore, PhoneTopBar } from './comic/PhoneBars'
import { ComicLines } from './comic/ComicText'
import { useLeftText } from './comic/useLeftText'
import { LineEditSheet, type TappedLine } from './comic/LineEditSheet'
import { ComicMoreMenu } from './comic/ComicMoreMenu'
import { ComicPageBadge } from './comic/ComicPageBadge'
import { useLowData } from './comic/lowData'
import { useOriginalPages } from './comic/useOriginalPages'
import { ComicPageView, FORBIDDEN_TEXT } from './comic/ComicPageView'
import { ScanlatePanel } from './comic/ScanlatePanel'
import { useWarningMenu } from './comic/useWarningMenu'
import {
  clampPage,
  comicHref,
  hashIsComic,
  isReadTranslated,
  readTranslatedJob,
  importFailureText,
  defaultPrefs,
  inRenderWindow,
  loadComicPrefs,
  sanitizePrefs,
  saveComicPrefs,
  readTypeReading,
  savedComicPrefs,
  spreadDisplayOrder,
  textPages,
  type ComicPrefs,
  type RegionsState,
} from './comic/comicLogic'
import { useJumpRequest, usePageJump } from './comic/usePageJump'
import { readerClasses, usePagedReader } from './comic/usePagedReader'
import { pageFilter, useReaderLook } from './comic/readerLook'
import { useSpreads } from './comic/useSpreads'
import { useReadAhead } from './comic/useReadAhead'
import { useTouched } from './comic/useTouched'
import './reader/reader.css'
import './comic/comic.css'
import { browserStorage } from '../hooks/usePersistedState'

const PROGRESS_DELAY_MS = 1000
// A page with no text boxes has nothing to fetch, and its picture is described as having no text.
const NO_REGIONS = { regions: [] }

// In-viewer moves replace the history entry, so Back leaves the comic
// instead of stepping back through every page.
function replacePage(id: number, page: number) {
  if (!hashIsComic(window.location.hash, id)) return
  window.location.replace(comicHref(id, page))
}

function ImportNote({ id, onDone }: { id: number; onDone: () => void }) {
  const importing = isReadTranslated(browserStorage(), id)
  const { job } = useJob(importing ? readTranslatedJob(browserStorage(), id) : null, { onDone })
  if (job && jobFailed(job))
    return (
      <p role="alert">
        Couldn’t import this chapter{importFailureText(job) ? `: ${importFailureText(job)}` : '.'}{' '}
        <a href={routeHref({ name: 'jobs', job: job.job_id })}>See Jobs for details.</a>
      </p>
    )
  return <p>{importing ? 'Importing…' : 'No pages to read yet. Upload page images or a PDF to translate them.'}</p>
}

export default function ComicPage({ id, page: routePage }: { id: number; page: number | null }) {
  const phone = useMediaQuery('(max-width: 640px)')
  const [title, setTitle] = useState<string | null>(null)
  const [sourceUrl, setSourceUrl] = useState<string | null>(null)
  const [data, setData] = useState<ComicPagesResponse | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [titleError, setTitleError] = useState<unknown>(null)
  const [titleTick, setTitleTick] = useState(0)
  // Saved page from the server (1 when unknown or not allowed).
  const [savedPage, setSavedPage] = useState<number | null>(null)
  // The saved page really came from the server. Until it has (or the reader
  // moves), nothing is saved, so a failed read never overwrites the resume point.
  const [progressKnown, setProgressKnown] = useState(false)
  // A page the viewer moved to; until then the start page (?page or saved).
  const [picked, setPicked] = useState<number | null>(null)
  const [resumeDismissed, setResumeDismissed] = useState(false)
  const [seenRoute, setSeenRoute] = useState(routePage)
  const [stored, setStored] = useState<ComicPrefs | null>(null)
  const [regions, setRegions] = useState<Record<number, RegionsState>>({})
  const [linesOpen, setLinesOpen] = useState(false)
  const [editing, setEditing] = useState<TappedLine | null>(null)
  const original = useOriginalPages()
  const [toolsOpen, setToolsOpen] = useState(false)
  // Phone: which settings group the Mode and Filters buttons open the sheet at, and the Chapters button's request to ChapterBar.
  const [settingsAt, setSettingsAt] = useState<{ section: string | null } | null>(null)
  const [chaptersSignal, setChaptersSignal] = useState(0)
  const [initialPage] = useState(routePage)
  const [chapterPrefs, setChapterPrefs] = useState<ChapterPrefs | null>(null)

  const stageRef = useRef<HTMLDivElement>(null)
  // The page the server already has, so an unchanged page is not re-sent.
  const lastSaved = useRef<number | null>(null)
  // Someone has gone to a page other than the one it opened on.
  const [moved, setMoved] = useState(false)
  const touched = useTouched()
  // Text-box requests already sent, by page id.
  const requested = useRef(new Set<number>())

  useEffect(() => {
    // Title A's link must not show on title B while B loads, or if B's load fails.
    setSourceUrl(null)
    setTitleError(null)
    let cancelled = false
    api.getDrama(id).then(
      (d) => {
        if (cancelled) return
        claimDrafts(d)
        setTitle(d.title_en || d.title_zh || `Title #${d.id}`)
        setSourceUrl(d.source_url ?? null)
      },
      (e) => {
        if (!cancelled) setTitleError(e)
      },
    )
    return () => {
      cancelled = true
    }
  }, [id, titleTick])

  const loadPages = useCallback(() => {
    comicApi.pages(id).then(
      (d) => {
        setError(null)
        setData(d)
      },
      setError,
    )
  }, [id])
  useEffect(() => {
    loadPages()
    comicApi.progress(id).then(
      (p) => {
        lastSaved.current = p.last_page
        setSavedPage(p.last_page)
        setProgressKnown(true)
      },
      // Unknown (refused or failed): start at page 1 but don't save it.
      () => setSavedPage(1),
    )
    // The server's choice wins so every device shows the title the same way; a
    // browser that already had its own pushes it up once instead.
    comicApi.viewPrefs(id).then(
      ({ view_prefs }) => {
        if (view_prefs) {
          const server = sanitizePrefs(view_prefs, { ...view_prefs, spread: view_prefs.spread ?? 'auto', coverAlone: view_prefs.coverAlone ?? true })
          setStored((now) => now ?? server)
          saveComicPrefs(browserStorage(), id, server)
        } else {
          const local = savedComicPrefs(browserStorage(), id)
          // What this browser holds may be another account's until /me answers; the next visit sends it then.
          if (local && accountKnown()) comicApi.saveViewPrefs(id, local).catch(() => {})
        }
      },
      () => {},
    )
  }, [id, loadPages])

  // After an upload or a Scanlate job: reload the page list (new pages, new
  // typeset images via image_version) and drop the cached text boxes.
  const refreshPages = useCallback(() => {
    loadPages()
    requested.current.clear()
    setRegions({})
  }, [loadPages])

  // The Translate panel unmounts when closed; its job must still reload the
  // pages when it finishes. While the panel is open it follows the job itself.
  const [watchedJob, setWatchedJob] = useState<string | null>(null)
  useJob(toolsOpen ? null : watchedJob, {
    onProgress: refreshPages,
    onDone: () => {
      setWatchedJob(null)
      refreshPages()
    },
  })

  const count = data?.page_count ?? data?.pages.length ?? 0
  const pages = useMemo(() => data?.pages ?? [], [data])
  const chapters = useMemo(() => data?.chapters ?? [], [data])
  const cprefs = useMemo(() => chapterPrefs ?? loadChapterPrefs(browserStorage(), id), [chapterPrefs, id])
  const setCprefs = (next: ChapterPrefs) => {
    setChapterPrefs(next)
    saveChapterPrefs(browserStorage(), id, next)
  }
  const defaults = useMemo(() => defaultPrefs(data?.media_type, data?.reading_mode_default, readTypeReading(browserStorage(), data?.media_type)), [data])
  const prefs = useMemo(() => stored ?? loadComicPrefs(browserStorage(), id, defaults), [stored, id, defaults])
  const canTypeset = pages.some((p) => p.has_rendered)
  const scroller = useAutoScroll(prefs.mode === 'vertical' || prefs.mode === 'webtoon')
  // First page: ?page (clamped), else the saved page once it is known.
  const start =
    !data || count === 0
      ? null
      : initialPage !== null
        ? clampPage(initialPage, count)
        : savedPage !== null
          ? clampPage(savedPage, count)
          : null
  const wanted = picked ?? start
  // Pages marked "not part of the story" (unless shown) and, when reading one
  // chapter only, the other chapters are left out of the reading list.
  const wantedChapter = wanted !== null ? (pages[wanted - 1]?.chapter_id ?? null) : null
  const visible = useMemo(() => visibleOrdinals(pages, cprefs, wantedChapter), [pages, cprefs, wantedChapter])
  const current = wanted === null ? null : snapToVisible(wanted, visible, 1)
  const position = current === null ? 0 : visible.indexOf(current) + 1
  // Every listed page ignoring the one-chapter limit: chapter jumps and the overall position.
  const visibleAll = useMemo(() => visibleOrdinals(pages, { ...cprefs, chapterOnly: false }, null), [pages, cprefs])
  useReadAhead({ titleId: id, pages, visible, position, count, canTypeset, onFinished: loadPages })
  const resumed = initialPage === null && !resumeDismissed && start !== null && start > 1 ? start : null
  // Set after hiding or restoring pages: the reload shifts the layout, so the reader is put back on their page.
  const reanchor = useRef(false)
  const { activeJump, requestJump } = useJumpRequest(start)

  // The hash changed from outside (typed, Back/Forward): follow it. The
  // viewer's own replace() lands here too, already equal to the current page.
  if (routePage !== seenRoute) {
    setSeenRoute(routePage)
    if (routePage !== null && count && current !== null && clampPage(routePage, count) !== current) {
      const n = clampPage(routePage, count)
      setPicked(n)
      requestJump(n)
    }
  }

  // Put the start page in the hash (resume, or a clamped ?page).
  useEffect(() => {
    if (start !== null && picked === null && routePage !== start) replacePage(id, start)
  }, [start, picked, routePage, id])

  const setPrefs = (next: ComicPrefs) => {
    // Switching modes keeps the page.
    if (next.mode !== prefs.mode && current !== null) requestJump(current)
    setStored(next)
    saveComicPrefs(browserStorage(), id, next)
    // Best effort: a refused or failed save leaves the browser copy, which still works here.
    comicApi.saveViewPrefs(id, next).catch(() => {})
  }

  const go = useCallback(
    (n: number, fromScroll = false, free = false) => {
      if (!count) return
      const clamped = clampPage(n, count)
      // Moving past a hidden page lands on the next listed one.
      const target = fromScroll || free ? clamped : snapToVisible(clamped, visible, n < (current ?? clamped) ? -1 : 1)
      if (!fromScroll) {
        setResumeDismissed(true)
        requestJump(target)
      }
      if (target !== current && (!fromScroll || initialPage === null || touched.current)) setMoved(true)
      setPicked(target)
      replacePage(id, target)
    },
    [count, id, visible, current, requestJump, initialPage, touched],
  )

  const { warningMenu, flash, goToWarning } = useWarningMenu(id, data, current, go)
  const lowData = useLowData(), { look, setLook } = useReaderLook(phone), japanese = data?.source_language === 'ja'
  const srcFor = useCallback(
    (p: ComicPageInfo) => comicImageUrl(id, p.id, prefs.typeset && p.has_rendered && !p.cover && !original.originals.has(p.id) ? 'rendered' : 'original', p.image_version, lowData.active ? 'low' : 'reader'),
    [id, prefs.typeset, original.originals, lowData.active],
  )
  const chapterSrcs = useMemo(() => storyPictures(pages, srcFor), [pages, srcFor]), { spreads, spread, label: spreadCounter, pagerLabel } = useSpreads(prefs, visible, pages, current, true)
  const { onTextTap, leftTextSheet } = useLeftText(stageRef, regions, data?.source_language || 'zh')
  const { paged, rtl, chrome, forbidden, figureRef, figures, onProblem, zoom, act, step, panels } = usePagedReader({ stageRef, pages, prefs, current, count, go, srcFor, spreads, panelsFor: id, tapZones: look.tapZones, invertTaps: look.invertTaps, phone, onTextTap })

  usePageJump({
    activeJump,
    current,
    vertical: prefs.mode === 'vertical' || prefs.mode === 'webtoon',
    pages,
    figures,
    stageRef,
    onVisible: (n) => go(n, true),
  })

  useEffect(() => {
    if (!reanchor.current || current === null) return
    reanchor.current = false
    requestJump(current)
    // Only a reloaded page list should re-anchor, not every move.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pages])

  // The pager works in positions within the reading list, not page numbers.
  const goListed = useCallback((i: number) => go(visible[i - 1] ?? i), [go, visible])

  // Save progress a second after the page settles; a refusal (no lines.edit) is ignored.
  // Without the server's saved page, or with one named by the address (an old tab would
  // overwrite a newer place just by loading), only a page the reader moved to is saved.
  // Only another page makes a new value: a page list that reloads must not date the page on show again.
  const savable = count > 0 && (moved || (progressKnown && initialPage === null))
  const pageToSave = useMemo(() => (current === null || !savable ? null : { id, page: current }), [id, current, savable])
  useDelayedSave(pageToSave, PROGRESS_DELAY_MS, (p, leaving, shownAt) => {
    sendWhenKnown(`comic.progress.${p.id}`, (f) => {
      // Asked when it is sent: a page put off and then turned back from must not be saved.
      if (lastSaved.current === p.page) return
      comicApi.saveProgress(p.id, p.page, shownAt, leaving ? keepaliveFetch : f).then(
        (r) => {
          lastSaved.current = r.last_page
        },
        () => {
          // Reading still works without saving.
        },
      )
    })
  })

  const applyMarks = useChapterMarks(id, setData, current === null || !moved ? null : finishedChapter(pages, chapters, spread ?? [current], visibleAll))

  // Text boxes for the page(s) in view, fetched once each.
  const textKey = current === null ? '' : (spread ?? textPages(current, count, prefs.mode)).join(',') // with Text off too: it is the picture's description
  const [textTick, setTextTick] = useState(0)
  // A failed request is forgotten, so asking again fetches it again.
  const retryText = (pageId: number) => {
    requested.current.delete(pageId)
    setRegions((r) => Object.fromEntries(Object.entries(r).filter(([k]) => Number(k) !== pageId)))
    setTextTick((n) => n + 1)
  }
  useEffect(() => {
    if (!textKey) return
    for (const n of textKey.split(',').map(Number)) {
      const p = pages[n - 1]
      if (!p || !(p.has_regions || p.has_left_text) || requested.current.has(p.id)) continue
      requested.current.add(p.id)
      comicApi.regions(id, p.id).then(
        (res) => setRegions((r) => ({ ...r, [p.id]: res })),
        (e: unknown) => setRegions((r) => ({ ...r, [p.id]: { error: e } })),
      )
    }
  }, [textKey, pages, id, textTick])

  const regionsFor = (p: ComicPageInfo): RegionsState | undefined | 'none' => (!p.has_regions ? 'none' : regions[p.id])
  const loadedText = (p: ComicPageInfo) => {
    const r = regions[p.id]
    return r && !('error' in r) ? r : null
  }
  const overlayFor = (p: ComicPageInfo) => (prefs.text ? loadedText(p) : null)

  const libraryHref = '#/library'
  const empty = data !== null && count === 0
  const currentPage = current !== null ? pages[current - 1] : undefined
  const z = zoom.zoom
  const zoomed = z.scale > 1

  const toolsButton = (
    <button
      type="button"
      className="comic-tools-btn"
      aria-pressed={toolsOpen}
      aria-controls={toolsOpen ? 'comic-scanlate' : undefined}
      // The panel sits beside the pages on a PC and in a sheet on a phone, so opening or closing it never moves the page.
      onClick={() => setToolsOpen((v) => !v)}
    >
      Translate
    </button>
  )
  const addButton = <AddComicButtons />
  // Boxes are edited with lines.edit; without it the editor would only show refusals.
  const canEdit = useHolds('lines.edit')
  // Always present once allowed, so the bar does not shift when the page list arrives.
  const editButton = canEdit && (
    <a className="comic-tools-btn" href={routeHref({ name: 'comic-edit', id, page: current })}>Editor</a>
  )
  const scopes = useMemo(
    () => scopeCounts(pages, chapters, currentPage?.chapter_id ?? null),
    [pages, chapters, currentPage],
  )
  // Its remembered choices are read as it mounts, so not before claimDrafts() has seen the title.
  const panel = title === null && titleError === null ? null : (
    <ScanlatePanel
      dramaId={id}
      pageId={currentPage?.id ?? null}
      typeset={prefs.typeset}
      pageNumber={currentPage ? current : null}
      pageIds={pages.map((p) => p.id)}
      scopes={scopes}
      onChanged={refreshPages}
      onJob={setWatchedJob}
      onGoToPage={goToWarning}
    />
  )

  const viewProps = { look, onLook: setLook, prefs, autoScroll: { speed: scroller.speed, onChange: scroller.setSpeed }, onChange: setPrefs, canTypeset, phone, japanese, lowData: lowData.mode, onLowData: lowData.setMode, panels }
  const view = (
    <ComicViewControl {...viewProps}>
      {phone && current !== null && count > 1 && <ComicGoTo count={visible.length || count} onGo={goListed} />}
    </ComicViewControl>
  )

  const toggles = !phone && !empty && <ComicToggles prefs={prefs} onPrefs={setPrefs} canTypeset={canTypeset} page={currentPage} original={original} scale={z.scale} act={act} />

  const visibleSet = new Set(visible)
  const shownPages: [ComicPageInfo, number][] =
    paged
      ? spread
        ? spreadDisplayOrder(spread, rtl).flatMap((n): [ComicPageInfo, number][] => (pages[n - 1] ? [[pages[n - 1], n]] : []))
        : currentPage && current !== null
          ? [[currentPage, current]]
          : []
      : pages.map((p, i): [ComicPageInfo, number] => [p, i + 1]).filter(([, n]) => visibleSet.has(n))
  const stage = current !== null && pages.length > 0 && (
    <div
      ref={stageRef}
      className={`comic-stage comic-stage-${prefs.mode}${zoomed ? ' comic-zoomed' : ''}${spread && spread.length > 1 ? ' comic-stage-spread' : ''}`}
      data-testid="comic-stage"
      style={{ filter: pageFilter(look) }}
      {...zoom.handlers}
    >
      <div
        className="comic-zoom-layer"
        style={zoomed ? { transform: `translate(${z.x}px, ${z.y}px) scale(${z.scale})` } : undefined}
        data-testid="comic-zoom-layer"
      >
        {shownPages.map(([p, n]) => {
          // A divider where a new chapter starts (not above the very first page). Its pointer presses stay
          // its own: the stage's pointer capture would otherwise take the click away from the Back button.
          const at = chapterIndex(chapters, p.chapter_id)
          const startsChapter = at > 0 && chapterStart(chapters[at], visibleAll) === n
          return (
            <Fragment key={`${p.id}:${paged ? 'p' : 'v'}`}>
            {startsChapter && (
              <div className="comic-divider" role="separator" data-testid="comic-divider" onPointerDown={(e) => e.stopPropagation()} onPointerUp={(e) => e.stopPropagation()}>
                <span className="muted">Finished {chapterLabel(chapters[at - 1], at - 1)}</span>
                <strong>Next: {chapterLabel(chapters[at], at)}</strong>
                <span className="muted">{chapters[at].page_count} {chapters[at].page_count === 1 ? 'page' : 'pages'}</span>
                <button type="button" className="comic-divider-back" onClick={() => go(chapterStart(chapters[at - 1], visibleAll), false, true)}>
                  Back to {chapterLabel(chapters[at - 1], at - 1)}
                </button>
              </div>
            )}
            {p.hidden && <p className="comic-hidden-note muted">Hidden: not part of the story</p>}
            {p.cover && <p className="comic-hidden-note muted">Cover: left as drawn when translating</p>}
            <ComicPageView
              page={p}
              number={n} count={count}
              src={srcFor(p)}
              fit={prefs.fit}
              eager={paged || Math.abs(n - (current ?? 1)) <= 1}
              mounted={paged || inRenderWindow(n, current ?? 1)}
              regions={overlayFor(p)}
              described={p.has_regions ? loadedText(p) : NO_REGIONS}
              boxText={!phone}
              leftText={loadedText(p)}
              flashBoxes={flash?.page === n ? flash.boxes : undefined}
              onLineTap={canEdit ? (idx) => setEditing({ pageId: p.id, number: n, idx }) : undefined}
              menu={{ dramaId: id, title: title ?? '' }}
              peekSrc={prefs.typeset && p.has_rendered && !p.cover && !original.originals.has(p.id) ? comicImageUrl(id, p.id, 'original', p.image_version, lowData.active ? 'low' : 'reader') : undefined}
              onProblem={onProblem}
              figureRef={figureRef(n)}
              cropBorders={look.cropBorders} adStrips={japanese && look.trimAds ? adStripsFor(id, p, chapterSrcs) : undefined}
            />
            </Fragment>
          )
        })}
      </div>
    </div>
  )

  // Inside the sticky bar, so the chapter controls stay in reach while scrolling a long strip.
  const chapterBar =
    data && current !== null && count > 0 ? (
      <ChapterBar
        dramaId={id}
        pages={pages}
        chapters={chapters}
        current={current}
        visible={visibleAll}
        prefs={cprefs}
        hiddenCount={data.hidden_count ?? pages.filter((p) => p.hidden).length}
        onPrefs={setCprefs}
        onGo={(n) => go(n, false, true)}
        onChanged={() => {
          reanchor.current = true
          refreshPages()
        }}
        onMarks={applyMarks}
        compact={phone}
        openSignal={chaptersSignal}
      />
    ) : null

  const phoneChapterAt = chapterIndex(chapters, currentPage?.chapter_id)
  const phoneSubtitle = phoneChapterAt >= 0 && chapters.length > 1 ? chapterLabel(chapters[phoneChapterAt], phoneChapterAt) : ''
  const label = current !== null && count ? spreadCounter(visible.length || count) : data === null ? '- / -' : ''

  return (
    <div className={readerClasses(phone, chrome, prefs.mode, look.background)}>
      {phone ? (
        <>
          <PhoneTopBar
            backHref={libraryHref}
            title={title ?? (titleError ? 'This title' : 'Loading…')}
            subtitle={phoneSubtitle}
            original={{ page: currentPage, typeset: prefs.typeset, originals: original.originals, onToggle: original.toggle }}
            extra={empty ? <SourceLink href={sourceUrl} dramaId={id} /> : undefined}
          />
          {chapterBar}
        </>
      ) : (
        <div className="comic-top comic-head">
          <h1 className="visually-hidden">{title ?? (titleError ? 'This title' : 'Loading…')}</h1>
          <Breadcrumbs crumbs={routeCrumbs({ name: 'comic', id, page: null }, { title })} />
          <SourceLink href={sourceUrl} dramaId={id} className={buttonClass('secondary', 'sm')} />
          {current !== null && count > 0 ? (
            <ComicPager page={position} count={visible.length || count} rtl={rtl} onGo={goListed} onStep={spreads ? step : undefined} label={pagerLabel(visible.length || count)} />
          ) : (
            data === null && <ComicPager page={1} count={1} rtl={rtl} onGo={go} loading />
          )}
          {toggles}
          {!empty && <>{warningMenu}{toolsButton}</>}
          {!empty && <>{addButton}{editButton}{view}</>}
          {chapterBar}
        </div>
      )}
      {!empty && look.pageNumber && current !== null && label && <ComicPageBadge label={label} phone={phone} />}

      {resumed !== null && (
        <div className="banner reader-note" role="status">
          <span>Resumed at page {resumed}.</span>
          <button type="button" className="link" onClick={() => setResumeDismissed(true)}>Dismiss</button>
        </div>
      )}
      {forbidden && (
        <div className="banner error-banner" role="alert" data-testid="comic-forbidden">
          <strong>{FORBIDDEN_TEXT}</strong>
        </div>
      )}
      <RetryBanner error={titleError} what="this title" onRetry={() => setTitleTick((n) => n + 1)} />
      <RetryBanner
        error={error}
        what="the pages"
        onRetry={() => {
          setError(null)
          refreshPages()
        }}
      />

      {empty ? (
        <div className="comic-scanlate comic-empty">
          <ImportNote id={id} onDone={refreshPages} />
          {panel}
        </div>
      ) : !data || current === null ? (
        !error && <p className="muted">Loading…</p>
      ) : (
        <div className={!phone && (prefs.text || toolsOpen) ? 'comic-body comic-body-panel' : 'comic-body'}>
          {stage}
          {!phone && (toolsOpen || (prefs.text && currentPage)) && (
            <div className="comic-side">
              {toolsOpen && (
                <aside id="comic-scanlate" className="comic-panel comic-panel-flat" aria-label="Translate" tabIndex={-1}>
                  <button type="button" className="comic-panel-close" aria-label="Close Translate" onClick={() => setToolsOpen(false)}>×</button>
                  {panel}
                </aside>
              )}
              {prefs.text && currentPage && (
                <aside className="comic-panel comic-panel-flat" aria-label="Page text">
                  <h2>Page {current} text</h2>
                  <ComicLines page={current} state={regionsFor(currentPage)} onRetry={() => retryText(currentPage.id)} />
                </aside>
              )}
            </div>
          )}
        </div>
      )}

      {phone && !empty && (
        <PhoneBottomBar
          position={position}
          count={visible.length || count}
          label={label || '- / -'}
          rtl={rtl}
          onGo={goListed}
          chapter={chapters.length > 1 && phoneChapterAt >= 0 ? {
            hasPrev: phoneChapterAt > 0,
            hasNext: phoneChapterAt < chapters.length - 1,
            onPrev: () => go(chapterStart(chapters[phoneChapterAt - 1], visibleAll), false, true),
            onNext: () => go(chapterStart(chapters[phoneChapterAt + 1], visibleAll), false, true),
          } : null}
          onChapters={() => setChaptersSignal((n) => n + 1)}
          onMode={() => setSettingsAt({ section: 'reading' })}
          onFilters={() => setSettingsAt({ section: 'filters' })}
          onSettings={() => setSettingsAt({ section: null })}
          onTranslate={() => setToolsOpen((v) => !v)}
          toolsOpen={toolsOpen}
        />
      )}
      {phone && !empty && (
        <ComicPhoneSettings
          open={settingsAt !== null}
          onClose={() => setSettingsAt(null)}
          section={settingsAt?.section ?? null}
          {...viewProps}
        >
          <PhoneMore
            onText={currentPage ? () => { setSettingsAt(null); if (!prefs.text) setPrefs({ ...prefs, text: true }); setLinesOpen(true) } : null}
            warnings={warningMenu}
            menu={<ComicMoreMenu dramaId={id} sourceUrl={sourceUrl} editHref={canEdit ? routeHref({ name: 'comic-edit', id, page: current }) : null} />}
            goTo={current !== null && count > 1 ? <ComicGoTo count={visible.length || count} onGo={goListed} /> : null}
          />
        </ComicPhoneSettings>
      )}
      {phone && !empty && (
        <Sheet open={toolsOpen} title="Translate pages" onClose={() => setToolsOpen(false)}>
          <div id="comic-scanlate">{toolsOpen && panel}</div>
        </Sheet>
      )}
      {editing && <LineEditSheet dramaId={id} line={editing} onClose={() => setEditing(null)} onSaved={setWatchedJob} />}
      {leftTextSheet}
      {phone && currentPage && current !== null && (
        <PageTextSheet open={linesOpen} onClose={() => setLinesOpen(false)} page={current} state={regionsFor(currentPage)} onRetry={() => retryText(currentPage.id)} textOn={prefs.text} onHideBoxes={() => { setPrefs({ ...prefs, text: false }); setLinesOpen(false) }} />
      )}
    </div>
  )
}
