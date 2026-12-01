/** The desktop reader's Typeset, Text, Show Original and zoom buttons in the top bar. */
import type { ComicPageInfo } from '../../types/comic'
import { ZOOM, type ComicAction, type ComicPrefs } from './comicLogic'
import { ShowOriginalButton } from './PageOriginal'

type Props = {
  prefs: ComicPrefs
  onPrefs: (next: ComicPrefs) => void
  canTypeset: boolean
  page: ComicPageInfo | undefined
  original: { originals: ReadonlySet<number>; toggle: (page: ComicPageInfo | undefined) => void }
  scale: number
  act: (a: ComicAction) => void
}

export function ComicToggles({ prefs, onPrefs, canTypeset, page, original, scale, act }: Props) {
  const zoomed = scale > 1
  return (
    <div className="comic-toggles" role="group" aria-label="Show">
      <button
        type="button"
        aria-pressed={prefs.typeset && canTypeset}
        disabled={!canTypeset}
        title={canTypeset ? 'Show the typeset (translated) pages' : 'No page has been typeset yet'}
        onClick={() => onPrefs({ ...prefs, typeset: !prefs.typeset })}
      >
        Typeset
      </button>
      <button type="button" aria-pressed={prefs.text} onClick={() => onPrefs({ ...prefs, text: !prefs.text })}>
        Text
      </button>
      <ShowOriginalButton page={page} typeset={prefs.typeset} originals={original.originals} onToggle={original.toggle} />
      <span className="comic-zoom" role="group" aria-label="Zoom">
        <button type="button" aria-label="Zoom out" disabled={!zoomed} onClick={() => act('zoomOut')}>−</button>
        <button type="button" className="comic-zoom-level" aria-label={`${Math.round(scale * 100)}%, reset zoom`} disabled={!zoomed} onClick={() => act('zoomReset')}>
          {Math.round(scale * 100)}%
        </button>
        <button type="button" aria-label="Zoom in" disabled={scale >= ZOOM.max} onClick={() => act('zoomIn')}>+</button>
      </span>
    </div>
  )
}
