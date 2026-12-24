import { useEffect, useState } from 'react'

import { buttonClass } from './uiClasses'

// The question can open right where the button just pressed was, so the second press of a double click or double tap
// would say yes unread.
const READ_FIRST_MS = 800

/** Asked when a save is refused because it would put a private title in a series everyone sees (needsShareConfirm). */
export function ShareConfirm({ question = 'This title is private. Adding it to a shared series lets everyone see it.', busy, onConfirm, onCancel }: {
  question?: string; busy: boolean; onConfirm: () => void; onCancel: () => void
}) {
  const [ready, setReady] = useState(false)
  useEffect(() => {
    const timer = setTimeout(() => setReady(true), READ_FIRST_MS)
    return () => clearTimeout(timer)
  }, [])
  return (
    <div data-testid="share-confirm">
      <p role="alert">{question}</p>
      <div className="actions">
        <button type="button" className={buttonClass('secondary')} disabled={busy || !ready} onClick={onConfirm}>Add and share</button>
        <button type="button" className={buttonClass('ghost')} disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
    </div>
  )
}
