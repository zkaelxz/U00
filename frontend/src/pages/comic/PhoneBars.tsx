/** The phone comic reader's two slim bars, laid out like the reader mock. */
import type { ReactNode } from 'react'

import { Sheet } from '../../components/Sheet'
import type { ComicPageInfo } from '../../types/comic'
import { ComicLines } from './ComicText'
import type { RegionsState } from './comicLogic'

type TopProps = {
  backHref: string
  title: string
  subtitle: string
  original: { page: ComicPageInfo | undefined; typeset: boolean; originals: ReadonlySet<number>; onToggle: (page: ComicPageInfo | undefined) => void }
  // Shown instead of the Original pill when the title has no pages yet.
  extra?: ReactNode
}

export function PhoneTopBar({ backHref, title, subtitle, original, extra }: TopProps) {
  const { page, typeset, originals, onToggle } = original
  return (
    <header className="reader-phone-head comic-head pbar-top">
      <a href={backHref} className="pbar-circle" aria-label="Back to Library">‹</a>
      <div className="pbar-titles">
        <h1 className="reader-title">{title}</h1>
        {subtitle && <div className="pbar-sub">{subtitle}</div>}
      </div>
      {extra}
      {page && (
        <button type="button" className="pbar-pill" aria-label="Show Original" aria-pressed={originals.has(page.id)} disabled={!page.has_rendered || !typeset} onClick={() => onToggle(page)}>
          Original
        </button>
      )}
    </header>
  )
}

type BottomProps = {
  position: number
  count: number
  label: string
  rtl: boolean
  onGo: (n: number) => void
  chapter: { hasPrev: boolean; hasNext: boolean; onPrev: () => void; onNext: () => void } | null
  onChapters: () => void
  onMode: () => void
  onFilters: () => void
  onSettings: () => void
  onTranslate: () => void
  toolsOpen: boolean
}

const ACTIONS: { key: string; label: string; icon: string }[] = [
  { key: 'chapters', label: 'Chapters', icon: '☰' },
  { key: 'mode', label: 'Mode', icon: '⇄' },
  { key: 'filters', label: 'Filters', icon: '☼' },
  { key: 'settings', label: 'Settings', icon: '⚙' },
  { key: 'translate', label: 'Translate', icon: 'A' },
]

export function PhoneBottomBar({ position, count, label, rtl, onGo, chapter, onChapters, onMode, onFilters, onSettings, onTranslate, toolsOpen }: BottomProps) {
  const handlers: Record<string, () => void> = { chapters: onChapters, mode: onMode, filters: onFilters, settings: onSettings, translate: onTranslate }
  return (
    <div className="reader-bottom comic-bottom pbar-bottom">
      <div className="pbar-scrub-row">
        <button type="button" className="pbar-circle" aria-label="Previous chapter" disabled={!chapter?.hasPrev} onClick={chapter?.onPrev}>⇤</button>
        <div className="pbar-scrub">
          <input
            className="comic-scrubber"
            type="range"
            min={1}
            max={Math.max(1, count)}
            step={1}
            value={position}
            dir={rtl ? 'rtl' : 'ltr'}
            aria-label="Page"
            aria-valuetext={`Page ${position} of ${count}`}
            disabled={count <= 1}
            onChange={(e) => onGo(Number(e.target.value))}
          />
          <div className="pbar-scrub-labels"><span>1</span><span data-testid="comic-page-label">{label}</span><span>{count}</span></div>
        </div>
        <button type="button" className="pbar-circle" aria-label="Next chapter" disabled={!chapter?.hasNext} onClick={chapter?.onNext}>⇥</button>
      </div>
      <div className="pbar-actions">
        {ACTIONS.map((a) => (
          <button key={a.key} type="button" className="pbar-action" aria-pressed={a.key === 'translate' ? toolsOpen : undefined} onClick={handlers[a.key]}>
            <span className="pbar-circle" aria-hidden="true">{a.icon}</span>
            {a.label}
          </button>
        ))}
      </div>
    </div>
  )
}

/** The "More" group at the end of the phone settings sheet: what used to crowd the top bar. */
export function PhoneMore({ onText, warnings, menu, goTo }: { onText: (() => void) | null; warnings: ReactNode; menu: ReactNode; goTo: ReactNode }) {
  return (
    <div className="reader-prefs-form reader-prefs-grouped">
      <section aria-label="More">
        <h3>More</h3>
        <div className="actions">
          {onText && <button type="button" onClick={onText}>Page text</button>}
          {warnings}
          {menu}
        </div>
        {goTo}
      </section>
    </div>
  )
}

/** The current page's translated lines in a sheet, opened by Page text. */
export function PageTextSheet({ open, onClose, page, state, onRetry, textOn, onHideBoxes }: { open: boolean; onClose: () => void; page: number; state: RegionsState | undefined | 'none'; onRetry: () => void; textOn: boolean; onHideBoxes: () => void }) {
  return (
    <Sheet open={open} title={`Page ${page} text`} onClose={onClose}>
      <ComicLines page={page} state={state} onRetry={onRetry} />
      {textOn && <button type="button" onClick={onHideBoxes}>Hide text boxes</button>}
    </Sheet>
  )
}
