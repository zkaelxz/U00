/* Reader sheet for one tapped line: the original (fixable) with Copy, the English to fix, Save page (the editor's write path plus its render job) and Translate again (saves, then translates the box from the corrected original). */
import { useEffect, useMemo, useState } from 'react'

import { scanlateApi, scanlateJobId } from '../../api/scanlate'
import { copyText } from '../../components/clipboard'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Sheet } from '../../components/Sheet'
import { buttonClass } from '../../components/uiClasses'
import { useHolds } from '../../hooks/useHolds'
import { MAX_REGION_TEXT_CHARS, type ScanlatePageDetail } from '../../types/scanlate'
import { applyEdit, saveThenRedo, type EditorApi } from './editorState'

export interface TappedLine {
  pageId: number
  number: number
  idx: number
}

interface Props {
  dramaId: number
  line: TappedLine
  onClose: () => void
  // The render job started by Save page, so the reader can reload when it finishes.
  onSaved: (jobId: string) => void
}

export function LineEditSheet({ dramaId, line: { pageId, number, idx }, onClose, onSaved }: Props) {
  const [detail, setDetail] = useState<ScanlatePageDetail | null>(null)
  const [text, setText] = useState<string | null>(null)
  const [source, setSource] = useState<string | null>(null)
  // The redo starts a render, so a member without jobs.start would get a save and then a 403.
  const canRedo = useHolds('jobs.start')
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)

  const api = useMemo<EditorApi>(
    () => ({
      page: () => scanlateApi.page(dramaId, pageId),
      editRegion: (rid, edit) => scanlateApi.editRegion(dramaId, pageId, rid, edit),
      createRegion: (box, rev) => scanlateApi.createRegion(dramaId, pageId, { expected_rev: rev, region: box }),
      deleteRegion: (rid, rev) => scanlateApi.deleteRegion(dramaId, pageId, rid, rev),
      undo: (rev) => scanlateApi.undo(dramaId, pageId, rev),
      redoRegion: (rid, rev, mode) => scanlateApi.redoRegion(dramaId, pageId, rid, rev, mode),
      erase: (strokes, rev) => scanlateApi.erase(dramaId, pageId, rev, strokes),
    }),
    [dramaId, pageId],
  )

  useEffect(() => {
    let cancelled = false
    api.page().then(
      (p) => {
        if (!cancelled) setDetail(p)
      },
      (e) => {
        if (!cancelled) setError(e)
      },
    )
    return () => {
      cancelled = true
    }
  }, [api])

  // The reader's lines are keyed by idx; the editor's by region id.
  const region = detail?.regions.find((r) => r.idx === idx) ?? null
  const shown = text ?? region?.translated_text ?? ''
  const shownSource = source ?? region?.source_text ?? ''
  const valid = shown.length <= MAX_REGION_TEXT_CHARS && shownSource.length <= MAX_REGION_TEXT_CHARS

  const save = async (again: boolean) => {
    if (!detail || !region) return
    setBusy(true)
    setError(null)
    try {
      const fields = { translated_text: shown, source_text: shownSource }
      const start = { page: detail, error: null }
      const next = again ? await saveThenRedo(start, api, region.id, fields, 'translate') : await applyEdit(start, api, region.id, fields)
      if (next.error) {
        // What was typed stays, to be checked against the page as it is now and saved again.
        setDetail(next.page)
        setError(next.error)
        return
      }
      // The redo re-renders by itself under the title's job id; Save page starts the render here.
      onSaved(again ? scanlateJobId(dramaId) : (await scanlateApi.render(dramaId, pageId)).job_id)
      onClose()
    } catch (e) {
      setError(e)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Sheet open title={`Page ${number} text`} onClose={onClose}>
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
      {region && (
        <div className="comic-line-edit">
          <label className="ce-field">
            <span>Original</span>
            <textarea rows={2} maxLength={MAX_REGION_TEXT_CHARS} value={shownSource} onChange={(e) => setSource(e.target.value)} />
          </label>
          <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => copyText(shownSource)}>
            Copy
          </button>
          <label className="ce-field">
            <span>English</span>
            <textarea rows={3} maxLength={MAX_REGION_TEXT_CHARS} value={shown} onChange={(e) => setText(e.target.value)} />
          </label>
          <button type="button" className={buttonClass('primary')} disabled={busy || !valid} onClick={() => save(false)}>
            Save page
          </button>
          {canRedo && (
            <button type="button" className={buttonClass()} disabled={busy || !valid} onClick={() => save(true)}>
              Translate again
            </button>
          )}
        </div>
      )}
    </Sheet>
  )
}
