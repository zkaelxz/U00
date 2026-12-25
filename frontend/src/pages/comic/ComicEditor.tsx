/*
 * Comic text-box editor (#/comic/<id>/edit[?page=N]). Select a box on the page
 * to move it, resize it by a corner, or change its English, font, kind, size
 * and colour in the side panel; a drawn box starts as a bubble; Brush draws one the same way, then reads and translates it. Remove paints over a
 * leftover mark; Clean sends the strokes, the server paints that area out and redraws the page, and Undo takes them back. A drop or
 * Apply is one PATCH carrying the page rev from the last response
 * (editorState.ts), so each is one undo step. Translate again and Read again
 * save the draft, then redo the box (the server re-renders the page by itself). Save page
 * re-renders the typeset image now; leaving a page that changed since its last render (Previous,
 * Next or closing the editor) renders it in the background, so the reader and the export never
 * ship the old English. Text typed but not applied stays with its box (useBoxDrafts); a page change
 * or a link out asks about it first.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { comicApi, comicImageUrl } from '../../api/comic'
import { scanlateApi, scanlateJobId } from '../../api/scanlate'
import { ErrorBanner } from '../../components/ErrorBanner'
import { buttonClass } from '../../components/uiClasses'
import { CompareButton, CompareLayer } from './CompareLayer'
import { useCompare } from './useCompare'
import { useHolds } from '../../hooks/useHolds'
import { useJob, useJobRun } from '../../hooks/useJob'
import { routeHref } from '../../router'
import type { ComicPagesResponse } from '../../types/comic'
import { isActiveStatus } from '../../types/jobs'
import type { ScanlateRegion } from '../../types/scanlate'
import { editorHeading } from './chapterLogic'
import { drawnBox, moveBox, resizeBox, sameBox, screenToPage, type Box, type Corner } from './editorGeometry'
import { applyDrafts, applyEdit, brushBox, createBox, deleteBox, eraseStrokes, draftFields, saveThenRedo, undoEdit, type BoxDraft, type EditorApi, type EditorState } from './editorState'
import { EditorHeader } from './EditorHeader'
import { EditorPanel } from './EditorPanel'
import { LeaveBar } from './LeaveBar'
import { PictureStatusLine } from './PictureStatusLine'
import { CheckedControls } from './CheckedControls'
import { InkLayer, RemoveControls } from './RemoveBrush'
import { TextPreviewButton, TextPreviewLayer, TextPreviewNote, TextPreviewReason } from './TextPreview'
import { useBoxDrafts } from './useBoxDrafts'
import { useRemoveBrush } from './useRemoveBrush'
import { useStageTouchLock } from './useStageTouchLock'
import { useTextPreview } from './useTextPreview'
import { useLeaveRender } from './useLeaveRender'
import './comicEditor.css'

const CORNERS: Corner[] = ['nw', 'ne', 'sw', 'se']

interface Drag {
  regionId: number
  mode: 'move' | Corner
  startX: number
  startY: number
  start: Box
  scale: number
}

const boxOf = (r: ScanlateRegion): Box => ({ x: r.x, y: r.y, w: r.w, h: r.h })

/** A box in page pixels as a share of the stage, so it scales with the picture. */
const placed = (b: Box, page: { width: number; height: number }) => ({
  left: `${(b.x / page.width) * 100}%`,
  top: `${(b.y / page.height) * 100}%`,
  width: `${(b.w / page.width) * 100}%`,
  height: `${(b.h / page.height) * 100}%`,
})

function selectOnKey(e: React.KeyboardEvent, select: () => void) {
  if (e.key !== 'Enter' && e.key !== ' ') return
  e.preventDefault()
  select()
}

export default function ComicEditor({ id, page: routePage }: { id: number; page: number | null }) {
  const [pages, setPages] = useState<ComicPagesResponse | null>(null)
  const [loadError, setLoadError] = useState<unknown>(null)
  const [ed, setEd] = useState<EditorState>({ page: null, error: null })
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [live, setLive] = useState<{ regionId: number; box: Box } | null>(null)
  const [busy, setBusy] = useState(false)
  const brush = useRemoveBrush((e) => pagePoint(e), busy, async (strokes) => {
    const next = await run((state, a) => eraseStrokes(state, a, strokes))
    if (!next?.page || next.error || pageId === null) return false
    if (next.page.render_started !== false) watchRender(pageId, next.page.rev)
    return true
  })
  const [showOriginal, setShowOriginal] = useState(false)
  const compare = useCompare()
  const [jobId, setJobId, runKey] = useJobRun()
  const [jobError, setJobError] = useState<unknown>(null)
  const [tool, setTool] = useState<'select' | 'draw' | 'brush' | 'remove'>('select')
  const [drawing, setDrawing] = useState<Box | null>(null)
  const drawFrom = useRef<{ x: number; y: number } | null>(null)
  const stageRef = useRef<HTMLDivElement>(null)
  const drag = useRef<Drag | null>(null)
  const inFlight = useRef(false)
  const canRedo = useHolds('jobs.start')
  const [leaving, setLeaving] = useState<number | string | null>(null) // a page number, or the address of a link out of the editor

  const loadPages = useCallback(() => {
    comicApi.pages(id).then(
      (d) => {
        setLoadError(null)
        setPages(d)
      },
      setLoadError,
    )
  }, [id])
  useEffect(loadPages, [loadPages])

  const count = pages?.pages.length ?? 0
  const ordinal = pages ? Math.min(Math.max(routePage ?? 1, 1), Math.max(count, 1)) : 1
  const info = pages?.pages[ordinal - 1]
  const pageId = info?.id ?? null

  const api = useMemo<EditorApi | null>(
    () =>
      pageId === null
        ? null
        : {
            page: () => scanlateApi.page(id, pageId),
            editRegion: (rid, edit) => scanlateApi.editRegion(id, pageId, rid, edit),
            createRegion: (box, rev) => scanlateApi.createRegion(id, pageId, { expected_rev: rev, region: box }),
            deleteRegion: (rid, rev) => scanlateApi.deleteRegion(id, pageId, rid, rev),
            undo: (rev) => scanlateApi.undo(id, pageId, rev),
            redoRegion: (rid, rev, mode) => scanlateApi.redoRegion(id, pageId, rid, rev, mode),
            erase: (strokes, rev) => scanlateApi.erase(id, pageId, rev, strokes),
          },
    [id, pageId],
  )

  useEffect(() => {
    if (!api) return
    let cancelled = false
    api.page().then(
      (p) => {
        if (!cancelled) setEd({ page: p, error: null })
      },
      (e) => {
        if (!cancelled) setEd({ page: null, error: e })
      },
    )
    return () => {
      cancelled = true
    }
  }, [api])

  // A page the editor left holds no selection or drag.
  const [seenPage, setSeenPage] = useState(pageId)
  if (seenPage !== pageId) {
    setSeenPage(pageId)
    setEd({ page: null, error: null })
    setSelectedId(null)
    setLive(null)
    setDrawing(null)
    brush.reset()
  }

  const detail = ed.page
  const regions = useMemo(() => [...(detail?.regions ?? [])].sort((a, b) => a.idx - b.idx), [detail])
  const { current, kindChanged, unapplied, setDraft, forget, retranslated } = useBoxDrafts(regions, selectedId)
  const dirty = unapplied.length > 0
  if (leaving !== null && !dirty) setLeaving(null)
  // On a page change one render still holds the last page's detail, whose rev must not be filed under the new page.
  const leave = useLeaveRender({ id, pageId, rev: detail && detail.id === pageId ? detail.rev : null, dirty, jobId, onStarted: setJobId, onError: setJobError })
  const preview = useTextPreview(id, pageId, detail && detail.id === pageId ? detail.rev : null, dirty)
  const drawTool = tool !== 'select'
  useStageTouchLock(stageRef, drawTool, detail)

  const apiNow = useRef(api); apiNow.current = api // Next stays usable while a write answers; that answer is of the old page
  const run = async <S extends EditorState>(op: (state: EditorState, api: EditorApi) => Promise<S>): Promise<S | null> => {
    if (!api || inFlight.current) return null
    inFlight.current = true
    setBusy(true)
    try {
      const next = await op(ed, api)
      if (apiNow.current !== api) return null
      setEd({ page: next.page, error: next.error })
      return next
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }

  // A write that made the server start a re-render: follow that job, the page counts as drawn at `rev`.
  const watchRender = (page: number, rev: number) => {
    setJobError(null)
    setJobId(scanlateJobId(id))
    leave.markRendered(page, rev)
  }

  const job = useJob(jobId, {
    runKey,
    onDone: (j) => {
      leave.jobEnded(j.status === 'done')
      if (j.status === 'done') loadPages()
      else setJobError(new Error(j.error ?? j.message))
      setJobId(null)
    },
  })
  const rendering = isActiveStatus(job.status) || jobId !== null

  const save = async () => {
    setJobError(null)
    try {
      setJobId((await leave.renderNow()).job_id)
    } catch (e) {
      setJobError(e)
    }
  }

  const redo = async (box: BoxDraft, mode: 'both' | 'translate') => {
    const next = await run((state, a) => saveThenRedo(state, a, box.id, draftFields(box.draft), mode))
    if (!next?.page || next.error || pageId === null) return
    forget([box])
    retranslated(box.id)
    // The redo re-renders the page under the title's Scanlate job; watching it reloads the picture.
    watchRender(pageId, next.page.rev)
  }

  const leaveTo = (to: number | string, rev: number | null) => {
    leave.queueLeave(rev)
    if (typeof to === 'number') window.location.replace(routeHref({ name: 'comic-edit', id, page: to }))
    else window.location.assign(to)
  }
  const go = (n: number) => (dirty ? setLeaving(n) : leaveTo(n, detail?.rev ?? null))
  // A modified click opens another tab, which loses nothing here.
  const guardLink = (href: string, e: React.MouseEvent) => {
    if (!dirty || e.ctrlKey || e.metaKey || e.shiftKey) return
    e.preventDefault()
    setLeaving(href)
  }
  const apply = async (boxes: BoxDraft[], to: number | string | null = null) => {
    const next = await run((state, a) => applyDrafts(state, a, boxes))
    if (next) forget(next.saved)
    setLeaving(null)
    if (to !== null && next && !next.error && next.page) leaveTo(to, next.page.rev)
  }

  const beginDrag = (e: React.PointerEvent, r: ScanlateRegion, mode: Drag['mode']) => {
    const rect = stageRef.current?.getBoundingClientRect()
    if (!rect || !detail || busy) return
    e.stopPropagation()
    e.currentTarget.setPointerCapture(e.pointerId)
    setSelectedId(r.id)
    drag.current = { regionId: r.id, mode, startX: e.clientX, startY: e.clientY, start: boxOf(r), scale: rect.width / detail.width }
  }
  const dragged = (e: React.PointerEvent): Box | null => {
    const d = drag.current
    if (!d || !detail) return null
    const dx = screenToPage(e.clientX - d.startX, d.scale)
    const dy = screenToPage(e.clientY - d.startY, d.scale)
    return d.mode === 'move' ? moveBox(d.start, dx, dy, detail) : resizeBox(d.start, d.mode, dx, dy, detail)
  }
  // A handle's events bubble to its box, which must not handle the same drag twice.
  const moveDrag = (e: React.PointerEvent) => {
    e.stopPropagation()
    const box = dragged(e)
    if (box && drag.current) setLive({ regionId: drag.current.regionId, box })
  }
  const endDrag = async (e: React.PointerEvent) => {
    e.stopPropagation()
    const d = drag.current
    const box = dragged(e)
    drag.current = null
    if (!d || !box || sameBox(box, d.start)) {
      setLive(null)
      return
    }
    // The box stays where it was dropped until the server answers.
    setLive({ regionId: d.regionId, box })
    await run((state, a) => applyEdit(state, a, d.regionId, box))
    setLive(null)
  }

  const cancelDrag = () => {
    drag.current = null
    setLive(null)
  }
  const pagePoint = (e: React.PointerEvent) => {
    const rect = stageRef.current?.getBoundingClientRect()
    if (!rect || !detail) return null
    const scale = rect.width / detail.width
    return { x: screenToPage(e.clientX - rect.left, scale), y: screenToPage(e.clientY - rect.top, scale) }
  }
  const beginDraw = (e: React.PointerEvent) => {
    const p = pagePoint(e)
    if (!p || busy) return
    e.currentTarget.setPointerCapture(e.pointerId)
    drawFrom.current = p
  }
  const moveDraw = (e: React.PointerEvent) => {
    const p = pagePoint(e)
    if (drawFrom.current && p && detail) setDrawing(drawnBox(drawFrom.current, p, detail))
  }
  const cancelDraw = () => {
    drawFrom.current = null
    setDrawing(null)
  }
  const endDraw = async (e: React.PointerEvent) => {
    const from = drawFrom.current
    const p = pagePoint(e)
    cancelDraw()
    if (!from || !p || !detail) return
    const box = drawnBox(from, p, detail)
    if (!box) return
    setTool('select')
    const before = detail.regions.length
    const next = await run((state, a) => (tool === 'brush' ? brushBox : createBox)(state, a, box))
    const added = next?.page
    // Brush's read re-renders the page on the server; a plain drawn box does not.
    if (tool === 'brush' && next && !next.error && added && pageId !== null) watchRender(pageId, added.rev)
    if (next && !next.error && added && added.regions.length > before) setSelectedId(added.regions[added.regions.length - 1].id)
  }
  const remove = async (regionId: number) => {
    const next = await run((state, a) => deleteBox(state, a, regionId))
    if (next && !next.error) setSelectedId(null)
  }

  const shownBox = (r: ScanlateRegion): Box => (live?.regionId === r.id ? live.box : boxOf(r))
  const variant = showOriginal || !info?.has_rendered ? 'original' : 'rendered'
  const heading = pages ? editorHeading(pages, info, ordinal, count) : ''
  const error = ed.error ?? loadError ?? jobError

  return (
    <div className="ce">
      <EditorHeader
        id={id}
        page={ordinal}
        heading={heading}
        onFollow={guardLink}
        status={<>
          <PictureStatusLine
            failed={(jobError ?? job.error) !== null}
            drawing={rendering}
            message={isActiveStatus(job.status) ? (job.job?.message ?? '') : ''}
            undrawn={leave.unrendered || (info?.has_rendered === false && regions.length > 0)}
            loaded={detail !== null} retryDisabled={busy || pageId === null} onRetry={save} />
          {dirty && <TextPreviewReason />}
        </>}
      >
          <button type="button" className={buttonClass()} disabled={busy || !detail || detail.undo_depth === 0} onClick={() => run(undoEdit)}>
            Undo
          </button>
          <button type="button" className={buttonClass()} aria-pressed={showOriginal} onClick={() => { preview.setOn(false); setShowOriginal((v) => !v) }}>
            Show Original
          </button>
          <TextPreviewButton preview={preview} ready={detail !== null} dirty={dirty} onToggle={() => setShowOriginal(false)} />
          {pages && <CheckedControls id={id} pages={pages.pages} ordinal={ordinal} busy={busy} go={go} onChanged={loadPages} />}
          <button type="button" className={buttonClass()} disabled={ordinal <= 1} onClick={() => go(ordinal - 1)}>
            Previous
          </button>
          <button type="button" className={buttonClass()} disabled={ordinal >= count} onClick={() => go(ordinal + 1)}>
            Next
          </button>
          <button type="button" className={buttonClass('primary')} disabled={rendering || busy || pageId === null} onClick={save}>
            Save page
          </button>
      </EditorHeader>
      {leaving !== null && (
        <LeaveBar
          boxes={unapplied}
          busy={busy}
          onApply={() => apply(unapplied, leaving)}
          onDiscard={() => { forget(unapplied); leaveTo(leaving, detail?.rev ?? null) }}
          onStay={() => setLeaving(null)}
        />
      )}
      <ErrorBanner
        error={error}
        onDismiss={() => {
          setEd((s) => ({ ...s, error: null }))
          setLoadError(null)
          setJobError(null)
        }}
      />
      <TextPreviewNote preview={preview} selectedId={selectedId} onSelect={setSelectedId} />
      {detail && regions.length === 0 && <p className="ce-hint">No text boxes on this page. Use Draw or Brush to add one.</p>}
      <div className="ce-body">
        <div className="ce-canvas">
          <div className="ce-tools">
            {(['select', 'draw', 'brush', 'remove'] as const).map((t) => (
              <button key={t} type="button" className={buttonClass('secondary', 'sm')} aria-pressed={tool === t} onClick={() => setTool(t)}>
                {t[0].toUpperCase() + t.slice(1)}
              </button>
            ))}
            {tool === 'remove' && <RemoveControls brush={brush} busy={busy} allowed={canRedo} />}
          </div>
          {info && detail && (
            <div
              ref={stageRef}
              className="ce-stage"
              data-tool={tool}
              data-preview={preview.on || undefined}
              data-testid="ce-stage"
              style={{ aspectRatio: `${detail.width} / ${detail.height}`, width: `min(100%, calc(72vh * ${detail.width} / ${detail.height}))` }}
              onPointerDown={(e) => (tool === 'remove' ? brush.begin(e) : drawTool ? beginDraw(e) : setSelectedId(null))}
              onPointerMove={tool === 'remove' ? brush.move : drawTool ? moveDraw : undefined}
              onPointerUp={tool === 'remove' ? brush.end : drawTool ? endDraw : undefined}
              onPointerCancel={tool === 'remove' ? brush.cancel : drawTool ? cancelDraw : undefined}
              onPointerLeave={tool === 'remove' ? brush.leave : undefined}
            >
              <img className="ce-img" alt="" draggable={false} src={comicImageUrl(id, info.id, variant, info.image_version)} />
              <CompareButton compare={compare} disabled={!info?.has_rendered || showOriginal} />
              {compare.on && variant === 'rendered' && <CompareLayer compare={compare} src={comicImageUrl(id, info.id, 'original', info.image_version)} />}
              {regions.map((r, i) => {
                const b = shownBox(r)
                const on = r.id === selectedId
                return (
                  <div
                    key={r.id}
                    className="ce-box"
                    data-testid={`ce-box-${r.id}`}
                    data-selected={on || undefined}
                    role="button"
                    tabIndex={0}
                    aria-label={`Text box ${i + 1}`}
                    aria-pressed={on}
                    style={placed(b, detail)}
                    onPointerDown={(e) => beginDrag(e, r, 'move')}
                    onPointerMove={moveDrag}
                    onPointerUp={endDrag}
                    onPointerCancel={cancelDrag}
                    onKeyDown={(e) => selectOnKey(e, () => setSelectedId(r.id))}
                  >
                    <span className="ce-num" aria-hidden="true">
                      {i + 1}
                    </span>
                    {on &&
                      CORNERS.map((c) => (
                        <span
                          key={c}
                          className={`ce-handle ce-handle-${c}`}
                          data-testid={`ce-handle-${c}`}
                          onPointerDown={(e) => beginDrag(e, r, c)}
                          onPointerMove={moveDrag}
                          onPointerUp={endDrag}
                          onPointerCancel={cancelDrag}
                        />
                      ))}
                  </div>
                )
              })}
              {preview.layout && <TextPreviewLayer layout={preview.layout} />}
              <InkLayer brush={brush} width={detail.width} height={detail.height} />
              {drawing && (
                <div className="ce-drawing" data-testid="ce-drawing" style={placed(drawing, detail)} />
              )}
            </div>
          )}
        </div>
        {current && (
          <EditorPanel
            number={current.number}
            draft={current.draft}
            kindChanged={kindChanged}
            busy={busy}
            canRedo={canRedo}
            setDraft={setDraft}
            onDelete={() => remove(current.id)}
            onApply={() => apply([current])}
            onTranslate={() => redo(current, 'translate')}
            onRead={() => redo(current, 'both')}
          />
        )}
      </div>
    </div>
  )
}
