// Chapter-wide find and replace of the English in a comic's text boxes: preview first, apply, and take the change back.
import { useState } from 'react'

import { scanlateApi } from '../../api/scanlate'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { Sheet } from '../../components/Sheet'
import { buttonClass } from '../../components/uiClasses'
import { useHolds } from '../../hooks/useHolds'
import type { ScanlateReplaceChange, ScanlateReplacePreview } from '../../types/scanlate'

export function FindReplace({ id }: { id: number }) {
  const canStart = useHolds('jobs.start')
  const canEdit = useHolds('lines.edit')
  const [open, setOpen] = useState(false)
  const [find, setFind] = useState('')
  const [replace, setReplace] = useState('')
  const [caseSensitive, setCaseSensitive] = useState(false)
  const [wholeWord, setWholeWord] = useState(false)
  const [preview, setPreview] = useState<ScanlateReplacePreview | null>(null)
  const [made, setMade] = useState<ScanlateReplaceChange[]>([])
  const [message, setMessage] = useState('')
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)
  if (!canEdit || !canStart) return null

  const body = { find, replace, case_sensitive: caseSensitive, whole_word: wholeWord }
  const step = async (work: () => Promise<void>) => {
    setBusy(true)
    setError(null)
    try {
      await work()
    } catch (e) {
      setError(e)
    } finally {
      setBusy(false)
    }
  }
  const edit = (change: () => void) => {
    change()
    setPreview(null)
    setMessage('')
  }
  const run = () => step(async () => setPreview(await scanlateApi.replacePreview(id, body)))
  const apply = () => step(async () => {
    const done = await scanlateApi.replaceApply(id, { ...body, expected_matches: preview?.matches ?? 0 })
    setMade(done.changed)
    setPreview(null)
    setMessage(`Changed ${done.changed.length} text boxes${done.skipped ? `, left ${done.skipped} that moved on` : ''}. Reload the editor to see the new text on this page.`)
  })
  const undo = () => step(async () => {
    const back = await scanlateApi.replaceUndo(id, made)
    setMade([])
    setMessage(`Put back ${back.restored} text boxes${back.skipped ? `; ${back.skipped} were edited since and were left` : ''}. Reload the editor to see them.`)
  })
  return (
    <>
      <button type="button" className={buttonClass()} onClick={() => setOpen(true)}>
        Find and replace
      </button>
      <Sheet open={open} title="Find and replace" onClose={() => setOpen(false)}>
        <div className="stack">
          <Field label="Find">
            <input type="text" value={find} maxLength={200} onChange={(e) => edit(() => setFind(e.target.value))} />
          </Field>
          <Field label="Replace with">
            <input type="text" value={replace} maxLength={2000} onChange={(e) => edit(() => setReplace(e.target.value))} />
          </Field>
          <label><input type="checkbox" checked={caseSensitive} onChange={(e) => edit(() => setCaseSensitive(e.target.checked))} /> Match case</label>
          <label><input type="checkbox" checked={wholeWord} onChange={(e) => edit(() => setWholeWord(e.target.checked))} /> Whole word</label>
          <ErrorBanner error={error} onDismiss={() => setError(null)} />
          {message && <p role="status">{message}</p>}
          {preview && (
            <div data-testid="replace-preview">
              <p>{preview.matches === 0 ? 'No text box matches.' : `${preview.matches} text boxes on ${preview.pages} pages would change${preview.too_many ? ' (too many at once, narrow the search)' : ''}.`}</p>
              <ul>
                {preview.samples.map((s) => (
                  <li key={s.region_id}>Page {s.page_id}: “{s.before}” becomes “{s.after}”</li>
                ))}
              </ul>
            </div>
          )}
          <div className="row">
            <button type="button" className={buttonClass('secondary')} disabled={busy || find.trim() === ''} onClick={run}>
              Preview
            </button>
            <button type="button" className={buttonClass('primary')} disabled={busy || !preview || preview.matches === 0 || preview.too_many} onClick={apply}>
              Replace all
            </button>
            <button type="button" className={buttonClass('secondary')} disabled={busy || made.length === 0} onClick={undo}>
              Undo last replace
            </button>
          </div>
        </div>
      </Sheet>
    </>
  )
}
