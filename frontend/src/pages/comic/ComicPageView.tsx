/*
 * One comic page: the image (sized from C1's width/height so nothing jumps
 * while it loads), the optional text boxes, and a plain message in place of
 * the image when it cannot load. Server text is only ever rendered as text.
 */
import { useEffect, useRef, useState, type CSSProperties, type Ref } from 'react'

import { probeFetchedImage, probeImage, type ImageProblem } from '../../api/comic'
import type { ComicPageInfo, ComicRegionsResponse } from '../../types/comic'
import { orderedLines, pageAlt, regionBox, type ComicFit } from './comicLogic'
import { mergeCrops, dropTouchedSides, useAdStrips } from './adStrips'
import { boxInCrop, useCrop } from './cropBounds'
import { PageActions } from './PageActions'
import { longPress, MENU_AFTER_PEEK_MS } from './pageActionsLogic'

export const FORBIDDEN_TEXT = 'Needs media playback permission — ask the owner.'

const PROBLEM_TEXT: Record<ImageProblem, string> = {
  forbidden: FORBIDDEN_TEXT,
  missing: "This page's image is missing.",
  failed: "This page's image could not be loaded.",
}

// Long enough between them, and in total, for a full queue of page requests on the PC to drain.
const RETRY_DELAYS_MS = [1000, 2000, 4000, 8000, 8000]

type Props = {
  page: ComicPageInfo
  number: number
  count: number
  src: string
  fit: ComicFit
  eager: boolean
  // False: only the sized box is drawn, so the browser can free the decoded image.
  mounted?: boolean
  // Text boxes to draw (null: text off, or not loaded yet).
  regions: ComicRegionsResponse | null
  // The page's text for the picture's description, drawn or not (null: not loaded yet).
  described?: { regions: ComicRegionsResponse['regions'] } | null
  // Phone: numbered boxes only (the lines are in the sheet). Desktop: the text too.
  boxText: boolean
  // Set when a tap on a text box should open it for editing.
  onLineTap?: (idx: number) => void
  // Text left as drawn on this page: marks where a tap shows its English (drawn as nothing).
  leftText?: ComicRegionsResponse | null
  // Box numbers to mark (from a warning that names them).
  flashBoxes?: number[]
  // Set where a held finger or a right-click on the picture opens the page menu (save, share, cover).
  menu?: { dramaId: number; title: string }
  // The original picture, set while the page shows its translation: holding a finger on the page shows it until release.
  peekSrc?: string
  onProblem: (problem: ImageProblem) => void
  // For pictures the PC fetches when asked: ask again while it is too busy to give one.
  retryBusy?: boolean
  figureRef?: Ref<HTMLElement>
  // Trim the page's blank margin (measured once the picture is in).
  cropBorders?: boolean
  // Set to trim strips that repeat across the chapter: its id, the chapter's page pictures and the title they belong to.
  adStrips?: { key: string; srcs: string[]; series: string }
}

export function ComicPageView({ page, number, count, src, fit, eager, mounted = true, regions, described = null, boxText, onLineTap, leftText = null, flashBoxes, menu, peekSrc, onProblem, figureRef, retryBusy = false, cropBorders = false, adStrips }: Props) {
  const [menuOpen, setMenuOpen] = useState(false)
  const [peeking, setPeeking] = useState(false)
  const [touched, setTouched] = useState(false)
  // A phone has no right-click, so holding on after the peek is still how its page menu opens.
  useEffect(() => {
    if (!peeking) return undefined
    const t = setTimeout(() => {
      setPeeking(false)
      setMenuOpen(true)
    }, MENU_AFTER_PEEK_MS)
    return () => clearTimeout(t)
  }, [peeking])
  const onLongPress = menu ? (peekSrc ? () => setPeeking(true) : () => setMenuOpen(true)) : undefined
  const shownSrc = peeking && peekSrc ? peekSrc : src
  const [press] = useState(() => longPress())
  useEffect(() => press.cancel, [press])
  const endPress = () => {
    press.cancel()
    setPeeking(false)
  }
  const [problem, setProblem] = useState<{ src: string; kind: ImageProblem } | null>(null)
  const shownProblem = problem && problem.src === shownSrc ? problem.kind : null
  const [retries, setRetries] = useState({ src: '', done: 0, pending: false })
  const retried = retries.src === shownSrc ? retries.done : 0
  useEffect(() => {
    if (!retries.pending) return undefined
    const t = setTimeout(() => setRetries((r) => ({ ...r, done: r.done + 1, pending: false })), RETRY_DELAYS_MS[retries.done])
    return () => clearTimeout(t)
  }, [retries])
  const w = page.width && page.width > 0 ? page.width : null
  const h = page.height && page.height > 0 ? page.height : null

  useEffect(() => {
    if (shownProblem) onProblem(shownProblem)
  }, [shownProblem, onProblem])

  // A page without stored dimensions is a placeholder until its image loads.
  // Browsers anchor the scroll differently (the stylesheet turns native
  // anchoring off), so when one above the reader changes size, scroll by the
  // difference to keep what they are looking at in place.
  const innerRef = useRef<HTMLDivElement>(null)
  const sized = !!(w && h)
  // An unsized page keeps its loaded height while its image is released, so
  // the pages below don't move.
  const [measured, setMeasured] = useState<number | null>(null)
  useEffect(() => {
    const el = innerRef.current
    if (sized || !el || typeof ResizeObserver === 'undefined') return
    let last = el.getBoundingClientRect().height
    const ro = new ResizeObserver(() => {
      const box = el.getBoundingClientRect()
      const delta = box.height - last
      last = box.height
      setMeasured(box.height)
      if (delta !== 0 && box.bottom - delta <= 0) window.scrollBy(0, delta)
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [sized, src])

  const onError = () => {
    if (!retryBusy) {
      probeImage(shownSrc).then((kind) => setProblem({ src: shownSrc, kind }))
      return
    }
    probeFetchedImage(shownSrc).then((kind) => {
      if (kind === 'busy' && retried < RETRY_DELAYS_MS.length) setRetries({ src: shownSrc, done: retried, pending: true })
      // Counted like a retry, so a picture the browser can't draw doesn't ask forever.
      // One more than the waits, so a picture fetched on the last try is still shown.
      else if (kind === 'ready' && retried <= RETRY_DELAYS_MS.length) setRetries({ src: shownSrc, done: retried + 1, pending: false })
      // The PC also answers 404 when the site would not give the page, so it isn't reported as missing.
      else setProblem({ src: shownSrc, kind: kind === 'forbidden' ? kind : 'failed' })
    })
  }

  // Only a page with stored dimensions is trimmed: its box can then be sized without waiting for the picture.
  const sizedForTrim = mounted && !shownProblem && !!(w && h)
  const borderCrop = useCrop(shownSrc, cropBorders && sizedForTrim)
  const repeating = useAdStrips(adStrips?.key ?? '', adStrips?.srcs ?? [], adStrips?.series ?? '', shownSrc, !!adStrips && sizedForTrim)
  // Wait for the page's text boxes: a strip is trimmed only once we know no text reaches it.
  const textKnown = !page.has_regions || !!regions
  const textBoxes = regions ? regions.regions.map((r) => regionBox(r, regions.width, regions.height)) : []
  // A box that can't be placed means the text can't be ruled out, so nothing is trimmed.
  const adCrop = repeating && textKnown && !textBoxes.includes(null) ? dropTouchedSides(repeating, textBoxes as NonNullable<(typeof textBoxes)[number]>[]) : null
  const crop = mergeCrops(borderCrop, adCrop)
  const inner: CSSProperties = {}
  if (!mounted && !sized && measured) inner.minHeight = `${measured}px`
  // The shown part of the page, in the picture's own pixels.
  const keepW = w && crop ? w * (1 - crop.l - crop.r) : w
  const keepH = h && crop ? h * (1 - crop.t - crop.b) : h
  if (keepW && keepH) {
    inner.aspectRatio = `${keepW} / ${keepH}`
    if (fit === 'height') inner.width = `min(100%, calc(var(--comic-avail-h) * ${keepW / keepH}))`
    if (fit === 'original') inner.width = `${keepW}px`
  }
  // The picture keeps its full size and slides under the trimmed frame.
  const imgStyle: CSSProperties | undefined = crop
    ? {
        position: 'absolute',
        maxWidth: 'none',
        width: `${100 / (1 - crop.l - crop.r)}%`,
        left: `${(-crop.l / (1 - crop.l - crop.r)) * 100}%`,
        top: `${(-crop.t / (1 - crop.t - crop.b)) * 100}%`,
      }
    : undefined
  if (crop) inner.overflow = 'hidden'

  // Boxes are in the original image's pixels; the typeset image has the same size.
  const bw = regions?.width ?? w
  const bh = regions?.height ?? h
  const lines = regions ? orderedLines(regions.regions) : []
  const byIdx = new Map((regions?.regions ?? []).map((r) => [r.idx, r]))

  return (
    <figure
      ref={figureRef}
      className={`comic-page comic-fit-${fit}`}
      data-page={number}
      data-testid="comic-page"
      aria-label={`Page ${number} of ${count}`}
    >
      <div ref={innerRef} className={shownProblem ? 'comic-page-inner comic-page-broken' : 'comic-page-inner'} style={inner}>
        {shownProblem ? (
          <p className="comic-page-problem" role="note">
            <span>Page {number}</span>
            <span>{PROBLEM_TEXT[shownProblem]}</span>
          </p>
        ) : mounted ? (
          <img
            // A new element is what makes the browser ask for the same address again.
            key={retried}
            src={shownSrc}
            alt={pageAlt(number, described)}
            width={w ?? undefined}
            height={h ?? undefined}
            loading={eager ? 'eager' : 'lazy'}
            fetchPriority={eager ? 'high' : 'auto'}
            decoding="async"
            draggable={false}
            style={imgStyle}
            onError={onError}
            // Touch only: a mouse has the right-click, and holding its button is how a zoomed page is dragged.
            onPointerDown={onLongPress ? (e) => {
              setTouched(e.pointerType !== 'mouse')
              if (e.pointerType !== 'mouse') press.down({ x: e.clientX, y: e.clientY }, e.isPrimary ? 1 : 2, onLongPress)
            } : undefined}
            onPointerMove={onLongPress ? (e) => press.move({ x: e.clientX, y: e.clientY }) : undefined}
            onPointerUp={endPress}
            onPointerCancel={endPress}
            onPointerLeave={endPress}
            onContextMenu={onLongPress ? (e) => {
              e.preventDefault()
              // The browser's own touch long-press also fires this; the hold timers above already handle touch.
              if (peekSrc && touched) return
              press.cancel()
              setMenuOpen(true)
            } : undefined}
          />
        ) : null}
        {!shownProblem && mounted && lines.length > 0 && (
          <div className="comic-boxes" data-testid="comic-boxes">
            {lines.map((l, i) => {
              const r = byIdx.get(l.idx)
              const whole = r ? regionBox(r, bw, bh) : null
              const box = whole && crop ? boxInCrop(whole, crop) : whole
              if (!box) return null
              return (
                <div
                  key={l.idx}
                  className={boxText ? 'comic-box comic-box-text' : 'comic-box'}
                  data-tappable={onLineTap ? true : undefined}
                  data-flash={flashBoxes?.includes(i + 1) ? true : undefined}
                  onClick={onLineTap ? () => onLineTap(l.idx) : undefined}
                  style={{ left: `${box.left}%`, top: `${box.top}%`, width: `${box.width}%`, height: `${box.height}%` }}
                >
                  <span className="comic-box-num">{i + 1}</span>
                  {boxText && <span className="comic-box-line">{l.text}</span>}
                </div>
              )
            })}
          </div>
        )}
        {!shownProblem && mounted && leftText?.left_as_drawn?.map((r) => {
          const whole = regionBox(r, leftText.width ?? w, leftText.height ?? h)
          const box = whole && crop ? boxInCrop(whole, crop) : whole
          return box && (
            <span
              key={r.idx}
              className="comic-left-text"
              data-left-text={`${page.id}:${r.idx}`}
              style={{ left: `${box.left}%`, top: `${box.top}%`, width: `${box.width}%`, height: `${box.height}%` }}
            />
          )
        })}
      </div>
      {/* Mounted only while open: a long strip has hundreds of pages and each sheet is a dialog. */}
      {menu && menuOpen && (
        // The stage captures the pointer on a press (to drag a zoomed page), which would take the sheet's clicks.
        <div onPointerDown={(e) => e.stopPropagation()}>
          <PageActions dramaId={menu.dramaId} title={menu.title} pick={{ number, src }} onClose={() => setMenuOpen(false)} />
        </div>
      )}
    </figure>
  )
}
