/** The bar over a TV-mode Live view: layout, picture and text size, the original line and Exit. It stays until Hide controls. */
import { useEffect, useRef, type KeyboardEvent } from 'react'

import type { TvVideo } from './useTvMode'
import type { TvTextSize } from './tvSize'
import { TV_SIZES, TV_SPLITS, type TvSplit } from './tvSize'

const PLACES: { value: TvVideo; label: string }[] = [
  { value: 'side', label: 'Beside' },
  { value: 'above', label: 'Above' },
  { value: 'off', label: 'No video' },
]

type Props = {
  shown: boolean
  /** Whether a picture could be shown, which is when its place means anything. */
  hasPicture: boolean
  video: TvVideo
  onVideo: (v: TvVideo) => void
  showOriginal: boolean
  onShowOriginal: (v: boolean) => void
  split: TvSplit
  onSplit: (s: TvSplit) => void
  textSize: TvTextSize
  onTextSize: (s: TvTextSize) => void
  onExit: () => void
  /** Absent while the bar must stay up (a session that has ended). */
  onHide?: () => void
}

export function TvBar({ shown, hasPicture, video, onVideo, showOriginal, onShowOriginal, split, onSplit, textSize, onTextSize, onExit, onHide }: Props) {
  const bar = useRef<HTMLDivElement>(null)
  // A remote's arrow keys need a focused control to start from; Exit, so a bare Enter keeps its old meaning.
  useEffect(() => {
    if (shown && !bar.current?.contains(document.activeElement)) (bar.current?.querySelector<HTMLElement>('.live-tv-exit') ?? bar.current?.querySelector<HTMLElement>('button'))?.focus({ preventScroll: true })
  }, [shown])
  // Left and right walk the buttons: a remote has no pointer and may have no spatial navigation.
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return
    const items = Array.from(bar.current?.querySelectorAll<HTMLElement>('button') ?? [])
    const at = items.indexOf(document.activeElement as HTMLElement)
    if (at < 0) return
    e.preventDefault()
    items[(at + (e.key === 'ArrowRight' ? 1 : -1) + items.length) % items.length]?.focus()
  }
  const seg = (checked: boolean) => `live-tv-btn${checked ? ' is-on' : ''}`
  return (
    <div ref={bar} className="live-tv-bar" data-shown={shown || undefined} aria-hidden={!shown || undefined} inert={!shown || undefined} onKeyDown={onKeyDown}>
      <div className="live-tv-groups">
        {hasPicture && (
          <div className="live-tv-group">
            <span className="live-tv-label" aria-hidden="true">Layout</span>
            <div className="live-tv-seg" role="radiogroup" aria-label="Video">
              {PLACES.map((p) => (
                <button key={p.value} type="button" role="radio" aria-checked={video === p.value} className={seg(video === p.value)} onClick={() => onVideo(p.value)}>
                  {p.label}
                </button>
              ))}
            </div>
          </div>
        )}
        {hasPicture && video === 'side' && (
          <div className="live-tv-group">
            <span className="live-tv-label" aria-hidden="true">Picture size</span>
            <div className="live-tv-seg" role="radiogroup" aria-label="Picture size">
              {TV_SPLITS.map((s) => (
                <button key={s.value} type="button" role="radio" aria-checked={split === s.value} className={seg(split === s.value)} onClick={() => onSplit(s.value)}>
                  {s.label}
                </button>
              ))}
            </div>
          </div>
        )}
        <div className="live-tv-group">
          <span className="live-tv-label" aria-hidden="true">Text size</span>
          <div className="live-tv-seg" role="radiogroup" aria-label="Text size">
            {TV_SIZES.map((z) => (
              <button key={z.value} type="button" role="radio" aria-checked={textSize === z.value} aria-label={z.name} className={seg(textSize === z.value)} onClick={() => onTextSize(z.value)}>
                {z.label}
              </button>
            ))}
          </div>
        </div>
        <div className="live-tv-group">
          <span className="live-tv-label" aria-hidden="true">Lines</span>
          <div className="live-tv-seg">
            <button type="button" role="switch" aria-checked={showOriginal} className={seg(showOriginal)} onClick={() => onShowOriginal(!showOriginal)}>
              Original
            </button>
          </div>
        </div>
      </div>
      <div className="live-tv-end">
        <p className="live-tv-hint">{onHide ? 'Menu brings these back. ' : ''}Esc or Back leaves TV mode.</p>
        {onHide && <button type="button" className="live-tv-btn live-tv-quiet" onClick={onHide}>Hide controls</button>}
        <button type="button" className="live-tv-btn live-tv-exit" onClick={onExit}>Exit TV mode</button>
      </div>
    </div>
  )
}
