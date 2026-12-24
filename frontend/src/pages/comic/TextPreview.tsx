/* The editor's Preview text: the lines drawn over the page, and the sentences above it that say how it went. */
import { DisabledReason } from '../../components/DisabledReason'
import { ErrorBanner } from '../../components/ErrorBanner'
import { buttonClass } from '../../components/uiClasses'
import type { ScanlateLayoutPreview } from '../../types/scanlate'
import type { TextPreview } from './useTextPreview'

const boxes = (n: number) => `${n} ${n === 1 ? 'box' : 'boxes'}`

const REASON_ID = 'ce-preview-reason'

export function TextPreviewButton({ preview, ready, dirty, onToggle }: { preview: TextPreview; ready: boolean; dirty: boolean; onToggle: () => void }) {
  return (
    <button
      type="button"
      className={`${buttonClass()} ce-preview-btn`}
      aria-pressed={preview.on}
      disabled={!ready || dirty}
      aria-describedby={dirty ? REASON_ID : undefined}
      onClick={() => {
        onToggle()
        preview.setOn(!preview.on)
      }}
    >
      Preview text
    </button>
  )
}

/** Text typed but not applied is not in the preview, so the button waits for the panel's Apply. */
export function TextPreviewReason() {
  return <DisabledReason id={REASON_ID}>apply what you typed to use Preview text.</DisabledReason>
}

export function TextPreviewNote({ preview, selectedId, onSelect }: { preview: TextPreview; selectedId: number | null; onSelect: (id: number) => void }) {
  const { on, layout, loading, error } = preview
  if (error) {
    return (
      <div>
        <ErrorBanner error={error} onDismiss={() => preview.setOn(false)} />
        <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => preview.setOn(true)}>Retry</button>
      </div>
    )
  }
  if (!on) return null
  const placed = layout?.regions.length ?? 0
  const tiny = layout?.regions.filter((r) => r.tiny) ?? []
  const next = tiny[(tiny.findIndex((r) => r.id === selectedId) + 1) % tiny.length]
  return (
    <div className="ce-status">
      <span role="status">
        {loading ? 'Working out the layout…'
          : placed === 0 ? 'Nothing to place yet. Translate the page first.'
            : `Preview on: ${boxes(placed)} placed${tiny.length ? `, ${tiny.length} at a tiny size` : ''}.`}
      </span>
      {placed > 0 && <span>Positions and line breaks only. Final lettering can differ slightly.</span>}
      {tiny.length > 0 && (
        <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => onSelect(next.id)}>
          Show next tiny box
        </button>
      )}
    </div>
  )
}

export function TextPreviewLayer({ layout }: { layout: ScanlateLayoutPreview }) {
  return (
    <svg className="ce-layout" data-testid="ce-layout" viewBox={`0 0 ${layout.width} ${layout.height}`} aria-hidden="true">
      {layout.regions.map((r) =>
        r.lines.map((l, i) => (
          <g key={`${r.id}-${i}`} data-tiny={r.tiny || undefined} transform={r.angle ? `rotate(${r.angle} ${l.x + l.w / 2} ${l.y + l.h / 2})` : undefined}>
            <rect x={l.x} y={l.y} width={l.w} height={l.h} />
            <text x={l.x} y={l.y + l.h * 0.78} fontSize={l.h * 0.8} textLength={l.w} lengthAdjust="spacingAndGlyphs">
              {l.text}
            </text>
          </g>
        )),
      )}
    </svg>
  )
}
