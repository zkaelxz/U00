// The Watch page's "Translate an area": drag a box over the video (mouse or finger) and read its English in a panel
// of its own. The panel is not the subtitles; nothing is saved and the video keeps playing.
import { useEffect, useLayoutEffect, useRef, useState, type PointerEvent, type RefObject } from 'react'

import { translateArea, type AreaBox } from '../../api/watchArea'
import { ErrorBanner } from '../../components/ErrorBanner'
import { buttonClass } from '../../components/uiClasses'
import { boxFromDrag, pictureRect, placePanel, type Rect } from './areaLogic'

type Point = { x: number; y: number }

export function AreaCard({ id, boxRef, canRead, youtube }: {
  id: number
  boxRef: RefObject<HTMLElement | null>
  canRead: boolean
  /** The picture is YouTube's own player, which this page cannot read. */
  youtube: boolean
}) {
  const [picking, setPicking] = useState(false)
  const [picture, setPicture] = useState<Rect | null>(null)
  const [drag, setDrag] = useState<{ from: Point; to: Point } | null>(null)
  const [busy, setBusy] = useState(false)
  const [lines, setLines] = useState<string[] | null>(null)
  // Where the last box sat on screen, so its English can be drawn beside it on the video.
  const [shown, setShown] = useState<{ picture: Rect; box: Rect } | null>(null)
  const [at, setAt] = useState<{ left: number; top: number } | null>(null)
  const panelRef = useRef<HTMLDivElement | null>(null)
  const [error, setError] = useState<unknown>(null)
  const seq = useRef(0)

  const start = () => {
    const video = boxRef.current?.querySelector('video')
    if (!video) { setError(new Error('There is no picture to read yet.')); return }
    // The picture must be on screen to be dragged over, and the rectangle is taken after the page has settled there.
    video.scrollIntoView({ block: 'center', behavior: 'instant' as ScrollBehavior })
    requestAnimationFrame(() => {
      const r = video.getBoundingClientRect()
      setPicture(pictureRect({ left: r.left, top: r.top, width: r.width, height: r.height }, video.videoWidth, video.videoHeight))
      setError(null); setLines(null); setShown(null); setPicking(true)
    })
  }
  const stop = () => { setPicking(false); setDrag(null) }

  const read = async (box: AreaBox, where: { picture: Rect; box: Rect }) => {
    const video = boxRef.current?.querySelector('video')
    if (!video) return
    const mine = ++seq.current
    setBusy(true); setError(null)
    try {
      const got = await translateArea(id, video.currentTime, box)
      if (mine !== seq.current) return
      setLines(got.regions.map((r) => r.english))
      setAt(null)
      setShown(where)
    } catch (e) {
      if (mine === seq.current) setError(e)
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
    if (box) void read(box, { picture, box: px })
  }

  // Measured once the text is in, because its height is not known before.
  useLayoutEffect(() => {
    const el = panelRef.current
    if (!shown || !el) return
    setAt(placePanel(shown.picture, shown.box, { width: el.offsetWidth, height: el.offsetHeight }))
  }, [shown, lines])
  // A scrolled or resized page moves the video away from where the box was, so the answer is put away.
  useEffect(() => {
    if (!shown) return
    const close = () => { setShown(null); setAt(null) }
    window.addEventListener('scroll', close, true)
    window.addEventListener('resize', close)
    return () => { window.removeEventListener('scroll', close, true); window.removeEventListener('resize', close) }
  }, [shown])

  const rect = drag && {
    left: Math.min(drag.from.x, drag.to.x), top: Math.min(drag.from.y, drag.to.y),
    width: Math.abs(drag.from.x - drag.to.x), height: Math.abs(drag.from.y - drag.to.y),
  }

  if (youtube) {
    return (
      <section className="card" aria-label="Translate an area" data-testid="area-youtube">
        <p className="muted">
          This picture is playing in YouTube's own player, which this page can't read. Only a video kept on this PC
          can be read here; for YouTube, use Quick read in the browser extension or the phone.
        </p>
      </section>
    )
  }

  return (
    <section className="card watch-area" aria-label="Translate an area" data-testid="watch-area">
      <h3>Translate an area</h3>
      <p className="muted">Drag a box over a card, a chat comment or text in the picture. The English shows here, apart from the subtitles, and nothing is saved.</p>
      <div className="watch-card-actions">
        <button type="button" className={buttonClass('primary')} disabled={!canRead || busy} onClick={picking ? stop : start}>
          {picking ? 'Cancel' : busy ? 'Reading…' : 'Drag a box'}
        </button>
      </div>
      {!canRead && <p className="muted">Reading a picture uses a translating engine, which this account can't start.</p>}
      {error != null && <ErrorBanner error={error} />}
      {lines !== null && (
        <p className="muted" role="status" data-testid="area-status">
          {lines.length === 0 ? 'Nothing readable in that box. Try a tighter box around the text.' : 'The English is on the picture, beside your box.'}
        </p>
      )}
      {shown && lines !== null && (
        <div
          ref={panelRef} data-testid="area-answer"
          style={{
            position: 'fixed', zIndex: 900, left: at?.left ?? shown.picture.left, top: at?.top ?? shown.picture.top,
            visibility: at ? 'visible' : 'hidden', maxWidth: Math.max(120, Math.min(320, shown.picture.width - 16)),
            background: 'rgba(20,20,20,0.92)', color: '#fff', padding: '6px 28px 6px 10px', borderRadius: 6, fontSize: 14, lineHeight: 1.35,
          }}
        >
          {lines.length === 0 ? 'Nothing readable here.' : lines.map((t, i) => <div key={i}>{t}</div>)}
          <button type="button" aria-label="Close the English" onClick={() => { setShown(null); setAt(null) }}
            style={{ position: 'absolute', top: 2, right: 2, width: 22, height: 22, minHeight: 0, padding: 0, borderRadius: 11, lineHeight: 1 }}>×</button>
        </div>
      )}
      {picking && (
        <div
          data-testid="area-layer" role="presentation"
          style={{ position: 'fixed', inset: 0, zIndex: 1000, cursor: 'crosshair', touchAction: 'none', background: 'rgba(0,0,0,0.15)' }}
          onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={stop}
          onKeyDown={(e) => { if (e.key === 'Escape') stop() }}
        >
          {rect && <div style={{ position: 'fixed', ...rect, border: '2px dashed #fff', boxShadow: '0 0 0 1px #000' }} />}
        </div>
      )}
    </section>
  )
}
