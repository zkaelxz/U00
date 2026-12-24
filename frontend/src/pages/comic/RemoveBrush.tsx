// The editor's Remove brush controls and the strokes drawn over the page.
import { buttonClass } from '../../components/uiClasses'
import { strokePoints } from './editorGeometry'
import { MAX_BRUSH_RADIUS, MIN_BRUSH_RADIUS, type RemoveBrush } from './useRemoveBrush'

export function RemoveControls({ brush, busy, allowed }: { brush: RemoveBrush; busy: boolean; allowed: boolean }) {
  return (
    <div className="ce-remove" data-testid="ce-remove">
      <label>
        Brush size
        <input type="range" min={MIN_BRUSH_RADIUS} max={MAX_BRUSH_RADIUS} value={brush.radius} onChange={(e) => brush.setRadius(Number(e.target.value))} />
      </label>
      <button type="button" className={buttonClass('primary', 'sm')} disabled={busy || !allowed || brush.painted.length === 0} title={allowed ? undefined : 'Cleaning redraws the page, which needs the right to start jobs.'} onClick={brush.clean}>
        Clean painted area
      </button>
      <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy || brush.painted.length === 0} onClick={brush.clear}>
        Clear painting
      </button>
    </div>
  )
}

/** The strokes not sent yet, at the brush's real width over the page. */
export function InkLayer({ brush, width, height }: { brush: RemoveBrush; width: number; height: number }) {
  if (brush.painted.length === 0 && !brush.inking) return null
  const strokes = [...brush.painted, ...(brush.inking ? [{ r: brush.radius, p: strokePoints(brush.inking) }] : [])]
  return (
    <svg className="ce-ink" data-testid="ce-ink" viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
      {strokes.map((s, i) => (
        <polyline key={i} points={s.p.map((q) => q.join(',')).join(' ')} strokeWidth={2 * s.r + 1} />
      ))}
    </svg>
  )
}
