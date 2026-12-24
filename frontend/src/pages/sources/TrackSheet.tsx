/** The Track button of an open series and its sheet, which asks what should happen when a new chapter comes out. */
import { useId, useState } from 'react'

import { ErrorBanner } from '../../components/ErrorBanner'
import { Sheet } from '../../components/Sheet'
import { buttonClass } from '../../components/uiClasses'
import type { TrackedSeries } from '../../types/sources'
import { trackWith, type TrackChoice } from './trackChoice'

/**
 * `saveable`: the site hands over pages, so new chapters can be saved as CBZ. Without that there is nothing to choose,
 * and the button tracks at once instead of opening the sheet.
 */
export function TrackButton({ source, seriesId, dramaId, title, saveable, primary = false, onTracked }: {
  source: string
  seriesId: string
  dramaId: number | null
  title: string
  saveable: boolean
  primary?: boolean
  onTracked: (list: TrackedSeries[]) => void
}) {
  const [asking, setAsking] = useState(false)
  const [choice, setChoice] = useState<TrackChoice>('tell')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  // Tracked on the server, but a later step failed: the list is held back until its error has been read, because
  // reporting it swaps this button (and the error with it) for the Tracked state.
  const [held, setHeld] = useState<TrackedSeries[] | null>(null)
  const group = useId()
  const track = (c: TrackChoice) => {
    setBusy(true)
    setError(null)
    trackWith(source, seriesId, dramaId, c).then(
      ({ list, afterError }) => {
        setBusy(false)
        if (afterError) {
          setHeld(list)
          setError(afterError)
          return
        }
        setAsking(false)
        onTracked(list)
      },
      (e: unknown) => {
        setBusy(false)
        setError(e)
      },
    )
  }
  const close = () => {
    if (busy) return
    setAsking(false)
    setError(null)
    if (held) {
      setHeld(null)
      onTracked(held)
    }
  }
  return (
    <>
      <button
        type="button" className={buttonClass(primary ? 'primary' : 'secondary')} disabled={busy || !!held} aria-haspopup={saveable ? 'dialog' : undefined}
        onClick={() => (saveable ? setAsking(true) : track('tell'))}
      >
        {busy && !asking ? 'Tracking…' : '♡ Track'}
      </button>
      {!asking && <ErrorBanner error={error} onDismiss={close} describe={{ serverText: true }} />}
      {saveable && (
        <Sheet open={asking} title={`Track ${title}`} onClose={close}>
          <fieldset className="track-choice" aria-label="When a new chapter comes out">
            <label>
              <input type="radio" name={group} checked={choice === 'tell'} disabled={busy || !!held} onChange={() => setChoice('tell')} />
              <span><b>Tell me.</b><span className="muted">New chapters are listed under Updates with a count.</span></span>
            </label>
            <label>
              <input type="radio" name={group} checked={choice === 'save'} disabled={busy || !!held} onChange={() => setChoice('save')} />
              <span><b>Save as a file for offline.</b><span className="muted">Saves new chapters as CBZ.</span></span>
            </label>
          </fieldset>
          {held && <p className="muted" role="status">Tracked. New chapters are listed under Updates.</p>}
          <ErrorBanner error={error} onDismiss={held ? close : () => setError(null)} describe={{ serverText: true }} />
          <div className="actions">
            {held ? (
              <button type="button" className={buttonClass('primary')} onClick={close}>Done</button>
            ) : (
              <>
                <button type="button" className={buttonClass('primary')} disabled={busy} onClick={() => track(choice)}>
                  {busy ? 'Tracking…' : 'Track'}
                </button>
                <button type="button" className={buttonClass('ghost')} disabled={busy} onClick={close}>Cancel</button>
              </>
            )}
          </div>
        </Sheet>
      )}
    </>
  )
}
