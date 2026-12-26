// The "better wording" box under a line marked wrong: the suggestion teaches the learned style without opening the editor.
// What is typed lives in the page, which holds the card on this line while the box is open.
import { useState } from 'react'

import { ApiError } from '../../api/client'
import { listAllLines, sendLineFeedback } from '../../api/review'
import { buttonClass } from '../../components/uiClasses'
import type { ReviewLine } from '../../types/review'

export function LineFeedback({ id, line, text, onText, onSaved, onChanged }: {
  id: number
  line: ReviewLine
  /** null while the box is closed. */
  text: string | null
  onText: (text: string | null) => void
  onSaved: (line: ReviewLine) => void
  /** The title's lines as they are now, read again when this one had changed. */
  onChanged: (lines: ReviewLine[]) => void
}) {
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState('')

  const send = async () => {
    if (!text?.trim() || busy) return
    setBusy(true)
    setStatus('')
    try {
      onSaved(await sendLineFeedback(id, line.id, text, line.en))
      onText(null)
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        setStatus('This line changed. Check it, then try again.')
        // The next Send goes with the English on the page, so without this it would be refused every time.
        void listAllLines(id).then(onChanged, () => undefined)
      } else setStatus('Could not send it. Try again in a moment.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="watch-feedback">
      {text !== null ? (
        <>
          <label className="watch-feedback-label">
            Better wording (optional)
            <textarea value={text} rows={2} maxLength={2000} onChange={(e) => onText(e.target.value)} />
          </label>
          <button type="button" className={buttonClass()} disabled={busy || !text.trim()} onClick={() => void send()}>Send</button>
          <button type="button" className={buttonClass('ghost')} disabled={busy} onClick={() => onText(null)}>Cancel</button>
        </>
      ) : (
        <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => onText('')}>Suggest better wording</button>
      )}
      <span aria-live="polite">{status}</span>
    </div>
  )
}
