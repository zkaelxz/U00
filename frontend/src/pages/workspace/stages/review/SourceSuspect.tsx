import { useCallback, useEffect, useRef, useState } from 'react'

import { listLineIndex, mergeLines } from '../../../../api/restructure'
import { checkSourceText } from '../../../../api/sourceSuspect'
import { ErrorBanner } from '../../../../components/ErrorBanner'
import { buttonClass } from '../../../../components/uiClasses'
import { MisheardGroup } from './MisheardGroup'
import { lineNumber } from '../../../../lineNumber'
import type { MisheardSuggestion } from '../../../../types/misheard'
import type { SourceSuspectItem } from '../../../../types/sourceSuspect'

interface PanelProps {
  dramaId: number
  items: SourceSuspectItem[]
  misheard: { items: MisheardSuggestion[]; kept: number }
  onGoTo: (n: number) => void
  onListen?: (line: { id: number; idx: number; start: number; end: number }) => void
  onChanged: () => void
  onClose: () => void
}

// Each flagged line with why, and a "Merge with next" that is the ordinary
// merge (adjacent lines, refused if the list changed meanwhile). The check
// runs again afterwards because the merged line keeps the flag.
export function SourceSuspectPanel({ dramaId, items, misheard, onGoTo, onListen, onChanged, onClose }: PanelProps) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  // The list sits above the lines while its chip rides in the sticky toolbar, so pressed far down the
  // lines it would open out of sight and the chip would seem to do nothing.
  const panelRef = useRef<HTMLElement>(null)
  useEffect(() => {
    panelRef.current?.scrollIntoView?.({ block: 'center' })
  }, [])

  const merge = useCallback(
    async (item: SourceSuspectItem) => {
      if (item.next_line_id == null) return
      setBusy(true)
      try {
        const ids = (await listLineIndex(dramaId)).map((l) => l.id)
        await mergeLines(dramaId, [item.line_id, item.next_line_id], ids)
        await checkSourceText(dramaId)
        setError(null)
        onChanged()
      } catch (e) {
        setError(e)
      } finally {
        setBusy(false)
      }
    },
    [dramaId, onChanged],
  )

  return (
    <section ref={panelRef} className="review-suspect" aria-label="Check source text">
      <div className="review-suspect-head">
        <strong>{items.length > 0 ? 'Source text looks off' : 'Check source text'}</strong>
        <button type="button" className={buttonClass('ghost', 'sm')} onClick={onClose}>Close</button>
      </div>
      {items.length > 0 && (
        <p className="muted">Fix the transcription before translating; a bad source line gives an odd translation.</p>
      )}
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
      {(misheard.items.length > 0 || misheard.kept > 0) && (
        <MisheardGroup dramaId={dramaId} items={misheard.items} kept={misheard.kept} onGoTo={onGoTo} onListen={onListen} onChanged={onChanged} />
      )}
      <ul>
        {items.map((it) => (
          <li key={it.line_id} data-testid="suspect-item">
            <span>
              <button type="button" className="review-suspect-line" onClick={() => onGoTo(lineNumber(it.idx))}>
                #{lineNumber(it.idx)}
              </button>{' '}
              {it.zh} <span className="muted">· {it.note}</span>
            </span>
            {it.next_line_id !== null && (
              <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy} onClick={() => void merge(it)}>
                Merge with next{it.next_zh ? ` (“${it.next_zh}”)` : ''}
              </button>
            )}
          </li>
        ))}
      </ul>
    </section>
  )
}
