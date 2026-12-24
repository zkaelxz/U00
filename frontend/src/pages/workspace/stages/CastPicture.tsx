/*
 * A cast person's reference picture: the small tile in the cast list, and the dialog that cuts it
 * out of a page of the open comic. The server cuts the picture from the stored page, so the browser
 * only sends which page and which box.
 */
import { useEffect, useId, useRef, useState } from 'react'

import { comicApi, comicImageUrl, probeImage, type ImageProblem } from '../../../api/comic'
import { removeSeriesPersonPicture, seriesPersonPictureUrl, setSeriesPersonPicture } from '../../../api/seriesPeople'
import { ButtonLink } from '../../../components/Button'
import { ConfirmButton } from '../../../components/ConfirmButton'
import { DisabledReason } from '../../../components/DisabledReason'
import { EmptyState } from '../../../components/EmptyState'
import { ErrorBanner } from '../../../components/ErrorBanner'
import { Field } from '../../../components/Field'
import { RetryBanner } from '../../../components/RetryBanner'
import { Sheet } from '../../../components/Sheet'
import { buttonClass } from '../../../components/uiClasses'
import { useCancellableEffect } from '../../../hooks/useCancellableEffect'
import { usePcOnly } from '../../../hooks/usePcOnly'
import { routeHref } from '../../../router'
import type { SeriesCharacter } from '../../../types/autotuneGlossary'
import type { ComicPageInfo } from '../../../types/comic'
import { moveBox, resizeBox, screenToPage, type Box, type Corner, type PageSize } from '../../comic/editorGeometry'
import { boxAfterKey, boxProblem, centredBox, firstBox } from './castCrop'

/** An empty tile stands in for a picture that is not there or can't be shown (no media playback permission), never a broken image. */
export function CastPicture({ seriesId, person }: { seriesId: number; person: SeriesCharacter }) {
  const [failed, setFailed] = useState('')
  const version = person.picture_version
  if (!version || failed === version) return <span className="cast-picture cast-picture-none">{version ? 'Not shown' : 'No picture'}</span>
  return (
    <img
      className="cast-picture"
      alt={`Picture of ${person.character_name}`}
      src={seriesPersonPictureUrl(seriesId, person.id, version)}
      loading="lazy"
      onError={() => setFailed(version)}
    />
  )
}

interface CropProps {
  seriesId: number
  person: SeriesCharacter
  dramaId: number
  // Kept by the list, so the next person's picture starts on the page the last one came from.
  pageNumber: number
  onPage: (n: number) => void
  // The person's entry after their picture was set or removed.
  onSaved: (p: SeriesCharacter) => void
  onClose: () => void
}

/** Stays mounted with `person` null while closed, so the browser puts focus back on the button that opened it. */
export function CastPictureDialog({ person, onClose, ...rest }: Omit<CropProps, 'person'> & { person: SeriesCharacter | null }) {
  return (
    <Sheet open={person !== null} title={`Picture of ${person?.character_name ?? ''}`} className="cast-crop" onClose={onClose}>
      {person && <PictureForm key={person.id} person={person} onClose={onClose} {...rest} />}
    </Sheet>
  )
}

function PictureForm({ seriesId, person, dramaId, pageNumber, onPage, onSaved, onClose }: CropProps) {
  const [pages, setPages] = useState<ComicPageInfo[] | null>(null)
  const [loadError, setLoadError] = useState<unknown>(null)
  const [reloads, setReloads] = useState(0)
  const [cut, setCut] = useState<{ pageId: number; box: Box } | null>(null)
  const [busy, setBusy] = useState<'save' | 'remove' | null>(null)
  const [error, setError] = useState<unknown>(null)
  const reasonId = useId()
  const pc = usePcOnly()

  useCancellableEffect((cancelled) => {
    comicApi.pages(dramaId).then((r) => !cancelled() && setPages(r.pages), (e: unknown) => !cancelled() && setLoadError(e))
  }, [dramaId, reloads])

  const number = Math.min(Math.max(1, pageNumber), Math.max(1, pages?.length ?? 1))
  const page = pages?.[number - 1]
  const box = cut && cut.pageId === page?.id ? cut.box : null
  const problem = box && boxProblem(box)

  const run = (what: 'save' | 'remove', ask: Promise<SeriesCharacter>) => {
    setBusy(what)
    setError(null)
    ask.then(onSaved, (e: unknown) => {
      setBusy(null)
      setError(e)
    })
  }

  return (
    <>
      {person.picture_version && (
        <div className="cast-crop-now">
          <CastPicture seriesId={seriesId} person={person} />
          <span>Used now</span>
          {pc !== 'remote' && (
            <ConfirmButton
              name={`the picture of ${person.character_name}`}
              label="Remove picture…"
              confirmLabel="Confirm remove picture"
              verb="remove"
              size="sm"
              busy={busy === 'remove'}
              disabled={busy !== null}
              onConfirm={() => run('remove', removeSeriesPersonPicture(seriesId, person.id))}
            />
          )}
        </div>
      )}
      <RetryBanner error={loadError} what="the pages" onRetry={() => { setLoadError(null); setReloads((n) => n + 1) }} />
      {!pages && !loadError && <div className="skeleton-block cast-crop-view cast-crop-loading" role="status" aria-busy="true" aria-label="Loading the pages" />}
      {pages && !page && (
        <EmptyState variant="first-run" action={<ButtonLink href={routeHref({ name: 'drama', id: dramaId, stage: 'source', tab: 'add' })}>Add pages</ButtonLink>}>
          This comic has no pages to cut a picture from yet.
        </EmptyState>
      )}
      {pages && page && (
        <>
          <p className="muted cast-crop-hint">
            Put the box over one clear view of {person.character_name}, with nobody else in it. Drag it, or tap the page to move it there; drag a corner to size it.
            <span className="cast-crop-keys"> Arrow keys move it, and Shift with an arrow key sizes it.</span>
          </p>
          <PagePicker number={number} count={pages.length} onPage={onPage} />
          <PageCrop key={page.id} dramaId={dramaId} page={page} number={number} name={person.character_name} box={box} onBox={(b) => setCut({ pageId: page.id, box: b })} />
        </>
      )}
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
      <div className="actions">
        {page && (
          <button
            type="button"
            className={buttonClass('primary')}
            disabled={!box || !!problem || busy !== null}
            aria-describedby={problem ? reasonId : undefined}
            onClick={() => box && run('save', setSeriesPersonPicture(seriesId, person.id, { drama_id: dramaId, page_id: page.id, ...box }))}
          >
            {busy === 'save' ? 'Saving…' : 'Use this picture'}
          </button>
        )}
        <button type="button" className={buttonClass('secondary')} onClick={onClose}>Cancel</button>
        <DisabledReason id={reasonId}>{problem}</DisabledReason>
      </div>
    </>
  )
}

function PagePicker({ number, count, onPage }: { number: number; count: number; onPage: (n: number) => void }) {
  // What is being typed, which may be empty or out of range for a moment; the page only follows a real page number.
  const [typed, setTyped] = useState<string | null>(null)
  const step = (by: number) => {
    setTyped(null)
    onPage(number + by)
  }
  return (
    <div className="cast-crop-page">
      <button type="button" className={buttonClass('secondary')} disabled={number <= 1} aria-label="Previous page" onClick={() => step(-1)}>‹</button>
      <Field label="Page" unit={`of ${count}`}>
        <input
          type="number"
          inputMode="numeric"
          min={1}
          max={count}
          value={typed ?? number}
          onChange={(e) => {
            const n = Number(e.target.value)
            setTyped(e.target.value)
            if (Number.isInteger(n) && n >= 1 && n <= count) onPage(n)
          }}
          onBlur={() => setTyped(null)}
        />
      </Field>
      <button type="button" className={buttonClass('secondary')} disabled={number >= count} aria-label="Next page" onClick={() => step(1)}>›</button>
    </div>
  )
}

const CORNERS: Corner[] = ['nw', 'ne', 'sw', 'se']

const PROBLEM_TEXT: Record<ImageProblem, string> = {
  forbidden: 'Seeing the pages needs media playback permission. Ask the owner.',
  missing: "This page's picture is missing. Pick another page.",
  failed: "This page's picture could not be loaded. Pick another page, or close this and try again.",
}

// One page with the box over it. The box appears (through onBox) once the page's picture has loaded: before that
// there is nothing to place it by.
function PageCrop({ dramaId, page, number, name, box, onBox }: {
  dramaId: number
  page: ComicPageInfo
  number: number
  name: string
  box: Box | null
  onBox: (b: Box) => void
}) {
  // Taken from the loaded picture, which is what the server cuts; the page list can leave it out.
  const [size, setSize] = useState<PageSize | null>(null)
  const [problem, setProblem] = useState<ImageProblem | null>(null)
  const stage = useRef<HTMLDivElement>(null)
  const boxRef = useRef<HTMLDivElement>(null)
  const drag = useRef<{ mode: 'move' | Corner; x: number; y: number; start: Box; scale: number } | null>(null)
  // A press that starts on the box drags it; only one that starts on the page itself moves the box there.
  const placing = useRef(false)
  const byKey = useRef(false)
  const src = comicImageUrl(dramaId, page.id, 'original', page.image_version, 'reader')

  useEffect(() => {
    // The browser scrolls to a focused element when it gains focus, not when a key moves it out of view.
    if (byKey.current) boxRef.current?.scrollIntoView({ block: 'nearest' })
    byKey.current = false
  }, [box])

  if (problem) return <p className="error" role="alert">{PROBLEM_TEXT[problem]}</p>

  const begin = (e: React.PointerEvent, mode: 'move' | Corner) => {
    e.stopPropagation()
    placing.current = false
    const shown = stage.current?.getBoundingClientRect()
    if (!shown || !size || !box) return
    e.currentTarget.setPointerCapture(e.pointerId)
    drag.current = { mode, x: e.clientX, y: e.clientY, start: box, scale: shown.width / size.width }
  }
  // A corner's events bubble to the box, which must not handle the same drag twice.
  const move = (e: React.PointerEvent) => {
    e.stopPropagation()
    const d = drag.current
    if (!d || !size) return
    const dx = screenToPage(e.clientX - d.x, d.scale)
    const dy = screenToPage(e.clientY - d.y, d.scale)
    onBox(d.mode === 'move' ? moveBox(d.start, dx, dy, size) : resizeBox(d.start, d.mode, dx, dy, size))
  }
  const end = (e: React.PointerEvent) => {
    e.stopPropagation()
    drag.current = null
  }
  const place = (e: React.MouseEvent) => {
    const shown = stage.current?.getBoundingClientRect()
    if (!placing.current || !shown || !size || !box) return
    placing.current = false
    const scale = shown.width / size.width
    onBox(centredBox(box, { x: screenToPage(e.clientX - shown.left, scale), y: screenToPage(e.clientY - shown.top, scale) }, size))
  }
  const percent = (value: number, of: number) => `${(value / of) * 100}%`

  return (
    <div className="cast-crop-view">
      <div
        ref={stage}
        className="cast-crop-stage"
        data-testid="cast-crop-stage"
        style={page.width && page.height ? { aspectRatio: `${page.width} / ${page.height}` } : undefined}
        onPointerDown={() => { placing.current = true }}
        onClick={place}
      >
        <img
          alt={`Page ${number}`}
          src={src}
          draggable={false}
          onLoad={(e) => {
            const loaded = { width: e.currentTarget.naturalWidth, height: e.currentTarget.naturalHeight }
            setSize(loaded)
            if (!box) onBox(firstBox(loaded))
          }}
          onError={() => void probeImage(src).then(setProblem)}
        />
        {size && box && (
          <div
            ref={boxRef}
            className="cast-crop-box"
            data-testid="cast-crop-box"
            role="group"
            aria-label={`Box over ${name}`}
            tabIndex={0}
            style={{ left: percent(box.x, size.width), top: percent(box.y, size.height), width: percent(box.w, size.width), height: percent(box.h, size.height) }}
            onPointerDown={(e) => begin(e, 'move')}
            onPointerMove={move}
            onPointerUp={end}
            onPointerCancel={end}
            onKeyDown={(e) => {
              const next = boxAfterKey(box, e.key, e.shiftKey, size)
              if (!next) return
              e.preventDefault()
              byKey.current = true
              onBox(next)
            }}
          >
            {CORNERS.map((c) => (
              <span
                key={c}
                className={`cast-crop-corner cast-crop-${c}`}
                data-testid={`cast-crop-${c}`}
                onPointerDown={(e) => begin(e, c)}
                onPointerMove={move}
                onPointerUp={end}
                onPointerCancel={end}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
