// The Watch page's "Translate an area": a tool in the player's controls (full screen keeps it). Drag a box over the
// video, by mouse or finger, and its English shows beside the box, apart from the subtitles; nothing is saved and the
// video keeps playing.
import { useEffect, useLayoutEffect, useRef, useState, type PointerEvent, type RefObject } from 'react'
import { createPortal } from 'react-dom'

import { followArea, translateArea, type AreaBox } from '../../api/watchArea'
import { buttonClass } from '../../components/uiClasses'
import { boxFromDrag, panelWidth, pictureRect, placePanel, type Rect } from './areaLogic'

type Point = { x: number; y: number }
type Shown = { picture: Rect; box: Rect; lines: string[] | null; error: string }

// Full screen only shows the full-screen element's own children, so the layer goes in that when there is one.
/** How long after one read the next starts; a read itself takes a second or two more. */
const FOLLOW_MS = 1500
const layerHost = () => document.fullscreenElement ?? document.body

export function AreaTool({ id, boxRef, canRead }: { id: number; boxRef: RefObject<HTMLElement | null>; canRead: boolean }) {
  const [picking, setPicking] = useState(false)
  const [picture, setPicture] = useState<Rect | null>(null)
  const [drag, setDrag] = useState<{ from: Point; to: Point } | null>(null)
  const [busy, setBusy] = useState(false)
  const [shown, setShown] = useState<Shown | null>(null)
  const [at, setAt] = useState<{ left: number; top: number } | null>(null)
  const panelRef = useRef<HTMLDivElement | null>(null)
  const seq = useRef(0)
  // Keep translating: burned-in subtitles change all the time, so the box stays put and is read again while the video plays.
  const [keep, setKeep] = useState(false)
  const [following, setFollowing] = useState<{ box: AreaBox; where: { picture: Rect; box: Rect } } | null>(null)

  const video = () => boxRef.current?.querySelector('video') ?? null
  const put = (next: Shown | null) => { setAt(null); setShown(next); if (next === null) setFollowing(null) }

  const start = () => {
    const v = video()
    if (!v) return
    // The picture must be on screen to be dragged over, and its rectangle is taken after the page has settled there.
    v.scrollIntoView({ block: 'center', behavior: 'instant' as ScrollBehavior })
    requestAnimationFrame(() => {
      const r = v.getBoundingClientRect()
      setPicture(pictureRect({ left: r.left, top: r.top, width: r.width, height: r.height }, v.videoWidth, v.videoHeight))
      put(null); setPicking(true)
    })
  }
  const stop = () => { setPicking(false); setDrag(null) }

  const read = async (box: AreaBox, where: { picture: Rect; box: Rect }) => {
    const v = video()
    if (!v) return
    const mine = ++seq.current
    setBusy(true)
    try {
      const got = await translateArea(id, v.currentTime, box)
      if (mine === seq.current) put({ ...where, lines: got.regions.map((r) => r.english), error: '' })
    } catch (e) {
      if (mine === seq.current) put({ ...where, lines: null, error: e instanceof Error ? e.message : 'Could not read that box.' })
    } finally {
      if (mine === seq.current) setBusy(false)
    }
  }

  const down = (e: PointerEvent<HTMLDivElement>) => {
    e.currentTarget.setPointerCapture(e.pointerId)
    setDrag({ from: { x: e.clientX, y: e.clientY }, to: { x: e.clientX, y: e.clientY } })
  }
  const move = (e: PointerEvent<HTMLDivElement>) => { if (drag) setDrag({ ...drag, to: { x: e.clientX, y: e.clientY } }) }
  const up = (e: PointerEvent<HTMLDivElement>) => {
    if (!drag || !picture) return
    const to = { x: e.clientX, y: e.clientY }
    const box = boxFromDrag(picture, drag.from, to)
    const px = { left: Math.min(drag.from.x, to.x), top: Math.min(drag.from.y, to.y), width: Math.abs(drag.from.x - to.x), height: Math.abs(drag.from.y - to.y) }
    stop()
    if (!box) return
    if (keep) { put(null); setFollowing({ box, where: { picture, box: px } }) } else void read(box, { picture, box: px })
  }

  // The loop: one read at a time, a pause between them, and none while a paused video shows what was already read.
  useEffect(() => {
    if (!following) return
    let off = false
    let last = ''
    let lastAt = -1
    const step = async () => {
      const v = video()
      if (v && (!v.paused || v.currentTime !== lastAt)) {
        lastAt = v.currentTime
        try {
          const got = await followArea(id, v.currentTime, following.box, last)
          if (off) return
          if (got.changed) {
            last = got.text ?? ''
            setAt(null)
            setShown(got.english ? { ...following.where, lines: [got.english], error: '' } : null)
          }
        } catch (e) {
          if (off) return
          setShown({ ...following.where, lines: null, error: e instanceof Error ? e.message : 'Could not read that box.' })
          setFollowing(null)
          return
        }
      }
      if (!off) timer = window.setTimeout(() => { void step() }, FOLLOW_MS)
    }
    let timer = window.setTimeout(() => { void step() }, 0)
    return () => { off = true; window.clearTimeout(timer) }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [following, id])
  // Measured once the text is in, because its height is not known before.
  useLayoutEffect(() => {
    const el = panelRef.current
    if (!shown || !el) return
    setAt(placePanel(shown.picture, shown.box, { width: el.offsetWidth, height: el.offsetHeight }))
  }, [shown])
  // A scrolled or resized page moves the video away from where the box was, so the answer is put away.
  useEffect(() => {
    if (!shown) return
    const close = () => put(null)
    window.addEventListener('scroll', close, true)
    window.addEventListener('resize', close)
    return () => { window.removeEventListener('scroll', close, true); window.removeEventListener('resize', close) }
  }, [shown])

  const rect = drag && {
    left: Math.min(drag.from.x, drag.to.x), top: Math.min(drag.from.y, drag.to.y),
    width: Math.abs(drag.from.x - drag.to.x), height: Math.abs(drag.from.y - drag.to.y),
  }
  const text = shown && (shown.error || (shown.lines && shown.lines.length === 0 ? 'Nothing readable in that box. Try a tighter one.' : ''))

  return (
    <>
      <button
        type="button" className={buttonClass('secondary', 'sm')} data-testid="area-button" disabled={!canRead || busy}
        title={canRead ? 'Drag a box over a card, a chat comment or text in the picture to read its English' : "Reading a picture uses a translating engine, which this account can't start"}
        onClick={picking ? stop : following ? () => put(null) : start}
      >
        {picking ? 'Cancel' : busy ? 'Reading…' : following ? 'Stop' : 'Translate an area'}
      </button>
      <label title="For burned-in subtitles: the box stays where you drew it and its English follows the video">
        <input type="checkbox" checked={keep} onChange={(e) => setKeep(e.target.checked)} disabled={!canRead || picking || following !== null} /> Keep translating
      </label>
      {picking && createPortal(
        <div
          data-testid="area-layer" role="presentation"
          style={{ position: 'fixed', inset: 0, zIndex: 2147483000, cursor: 'crosshair', touchAction: 'none', background: 'rgba(0,0,0,0.15)' }}
          onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={stop}
        >
          {rect && <div style={{ position: 'fixed', ...rect, border: '2px dashed #fff', boxShadow: '0 0 0 1px #000' }} />}
        </div>, layerHost())}
      {shown && createPortal(
        <div
          ref={panelRef} data-testid="area-answer" role="status"
          style={{
            position: 'fixed', zIndex: 2147482999, left: at?.left ?? shown.picture.left, top: at?.top ?? shown.picture.top,
            visibility: at ? 'visible' : 'hidden', width: panelWidth(shown.picture, shown.box), boxSizing: 'border-box',
            background: 'rgba(20,20,20,0.92)', color: '#fff', padding: '6px 28px 6px 10px', borderRadius: 6, fontSize: 14, lineHeight: 1.35,
            overflowWrap: 'anywhere',
          }}
        >
          {text ? text : shown.lines?.map((t, i) => <div key={i}>{t}</div>)}
          <button type="button" aria-label="Close the English" onClick={() => put(null)}
            style={{ position: 'absolute', top: 2, right: 2, width: 22, height: 22, minHeight: 0, padding: 0, borderRadius: 11, lineHeight: 1 }}>×</button>
        </div>, layerHost())}
    </>
  )
}

/** The picture is YouTube's own player, which this page cannot read. */
export function AreaYoutubeNote() {
  return (
    <p className="muted" data-testid="area-youtube">
      Translate an area isn't offered while the picture plays in YouTube's own player, which this page can't read. Only a
      video kept on this PC can be read here; for YouTube, use Quick read in the browser extension or the phone.
    </p>
  )
}
