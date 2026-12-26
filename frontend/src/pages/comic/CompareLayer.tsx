/* The editor's before/after slider: the original picture on the left of a divider, the drawn page on the right. */
import type { Compare } from './useCompare'
import { buttonClass } from '../../components/uiClasses'

export function CompareButton({ compare, disabled }: { compare: Compare; disabled: boolean }) {
  return (
    <button type="button" className={`${buttonClass('secondary', 'sm')} ce-compare-btn`} onPointerDown={(e) => e.stopPropagation()} aria-pressed={compare.on && !disabled} disabled={disabled} onClick={() => compare.setOn(!compare.on)}>
      Compare
    </button>
  )
}

export function CompareLayer({ compare, src }: { compare: Compare; src: string }) {
  return (
    <>
      <img className="ce-img ce-compare-img" alt="" draggable={false} src={src} style={{ clipPath: `inset(0 ${100 - compare.at}% 0 0)` }} />
      <span className="ce-compare-line" style={{ left: `${compare.at}%` }} aria-hidden="true" />
      {/* The slider sits on the stage, so it must not start a stroke or a deselect underneath it. */}
      <input
        className="ce-compare-range"
        type="range"
        min={0}
        max={100}
        value={compare.at}
        aria-label="Compare position"
        onChange={(e) => compare.setAt(Number(e.target.value))}
        onPointerDown={(e) => e.stopPropagation()}
      />
    </>
  )
}
