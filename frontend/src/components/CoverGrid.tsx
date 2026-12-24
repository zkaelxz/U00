import type { DramaSummary } from '../api/types'
import { nameLang } from '../hanScript'
import { mediaTypeLabel } from '../labels'
import { DramaTile } from './DramaCards'
import { cardProgress, dramaName, keepTextUnmarked, readAction, withShift, workspaceHref } from './libraryView'
import { buttonClass } from './uiClasses'

interface Props {
  items: DramaSummary[]
  selectedId: number | null
  onSelect: (id: number) => void
  selectMode?: boolean
  checked?: ReadonlySet<number>
  onToggle?: (id: number, range?: boolean) => void
  continuing?: ReadonlySet<number>
}

// The Library's cover shelf: big covers, the title and a progress bar under each.
export function CoverGrid({ items, selectedId, onSelect, selectMode, checked, onToggle, continuing }: Props) {
  const selecting = !!selectMode && !!onToggle
  return (
    <ul className={selecting ? 'cover-grid selecting' : 'cover-grid'} onMouseDown={selecting ? keepTextUnmarked : undefined}>
      {items.map((d) => {
        const title = dramaName(d)
        const progress = cardProgress(d)
        const on = !!checked?.has(d.id)
        const read = readAction(d, continuing?.has(d.id))
        const cover = <DramaTile d={d} />
        const bar = progress && (
          <span className="cover-bar" role="img" aria-label={progress.text} title={progress.text}>
            <span style={{ width: `${Math.round(progress.share * 100)}%` }} />
          </span>
        )
        if (selecting) {
          // The cell toggles on click; the hidden checkbox is the keyboard and screen-reader control and stops its own click so it is not counted twice.
          return (
            <li key={d.id} className={on ? 'cover-cell selected' : 'cover-cell'} onClick={(e) => onToggle(d.id, e.shiftKey)}>
              {cover}
              <input type="checkbox" className="visually-hidden" checked={on} onClick={(e) => e.stopPropagation()} onChange={(e) => onToggle(d.id, withShift(e))} aria-label={`Select ${title}`} />
              <span className="cover-title" lang={nameLang(title, d)}>{title}</span>
              {bar}
            </li>
          )
        }
        return (
          <li key={d.id} className={d.id === selectedId ? 'cover-cell selected' : 'cover-cell'}>
            <a className="cover-link" href={workspaceHref(d.id)} tabIndex={-1} aria-hidden="true">{cover}</a>
            <a className="cover-title" href={workspaceHref(d.id)} title={title} lang={nameLang(title, d)}>{title}</a>
            {d.media_type && <span className="cover-sub">{mediaTypeLabel(d.media_type)}</span>}
            {bar}
            <span className="cover-actions">
              <a className={buttonClass('ghost', 'sm')} href={read.href} aria-label={`${read.label} ${title}`}>{read.label}</a>
              <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => onSelect(d.id)} aria-label={`Details: ${title}`}>
                Details
              </button>
            </span>
          </li>
        )
      })}
    </ul>
  )
}
