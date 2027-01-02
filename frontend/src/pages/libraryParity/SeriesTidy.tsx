/** Library tools > Series: one-title series an import left behind, listed only when there is something to tidy. */
import { useState } from 'react'

import { getSeriesTidy, tidySeries, type SeriesTidyItem, type SeriesTidyPreview, type SeriesTidyResult } from '../../api/series'
import { ErrorBanner } from '../../components/ErrorBanner'
import { buttonClass } from '../../components/uiClasses'
import { useCancellableEffect } from '../../hooks/useCancellableEffect'
import { plural } from '../../labels'
import './seriesTidy.css'

export const outcomeText = (i: SeriesTidyItem) =>
  i.outcome === 'remove'
    ? 'Nothing saved, series removed'
    : `Names and characters stay with the title${i.glossary_terms || i.characters
      ? ` (${[i.glossary_terms > 0 && plural(i.glossary_terms, 'term'), i.characters > 0 && plural(i.characters, 'character')].filter(Boolean).join(', ')})`
      : ''}`

export function SeriesTidy({ onChanged }: { onChanged: () => void }) {
  const [preview, setPreview] = useState<SeriesTidyPreview | null>(null)
  const [ticked, setTicked] = useState<Set<number>>(new Set())
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState<SeriesTidyResult | null>(null)
  const [error, setError] = useState<unknown>(null)

  const load = (cancelled: () => boolean) => getSeriesTidy().then(
    (p) => {
      if (cancelled()) return
      setPreview(p)
      setTicked(new Set(p.items.filter((i) => i.pre_ticked).map((i) => i.series_id)))
    },
    () => undefined, // a phone or a remote sign-in gets 403: there is simply nothing to show
  )
  useCancellableEffect((cancelled) => { void load(cancelled) }, [])

  const toggle = (id: number) => setTicked((t) => { const n = new Set(t); if (!n.delete(id)) n.add(id); return n })
  const tidy = () => {
    setBusy(true)
    setError(null)
    tidySeries([...ticked]).then(
      (r) => { setBusy(false); setDone(r); setPreview(null); onChanged(); void load(() => false) },
      (e: unknown) => { setBusy(false); setError(e) },
    )
  }

  if (!preview?.items.length && !done) return null
  const items = preview?.items ?? []
  return (
    <div className="series-tidy" data-testid="series-tidy">
      {done && (
        <p role="status">
          Saved a copy of the library first.{' '}
          {done.removed.length > 0 && `${plural(done.removed.length, 'empty series')} removed. `}
          {done.kept_with_title.length > 0 && `${plural(done.kept_with_title.length, 'series')} now stay with their title. `}
          {done.skipped.length > 0 && `${plural(done.skipped.length, 'series')} changed since and were left alone.`}
        </p>
      )}
      {items.length > 0 && (
        <>
          <h3>Tidy up</h3>
          <p className="muted">
            {plural(items.length, 'series', 'series')} {items.length === 1 ? 'holds' : 'hold'} just one title and {items.length === 1 ? 'is' : 'are'} named
            after it. The titles stay in your Library. A copy of the library is saved before anything changes.
          </p>
          <ul className="series-tidy-list" aria-label="Series to tidy">
            {items.map((i) => (
              <li key={i.series_id}>
                <label>
                  <input type="checkbox" checked={ticked.has(i.series_id)} disabled={busy} onChange={() => toggle(i.series_id)} />
                  <span className="series-tidy-text">
                    <strong>{i.name}</strong>
                    <span className="muted">{outcomeText(i)}</span>
                  </span>
                </label>
              </li>
            ))}
          </ul>
          {preview && preview.left_out.length > 0 && (
            <p className="muted">
              Not listed: {preview.left_out.map((l) => `${plural(l.count, 'series', 'series')} ${l.reason}`).join('; ')}.
            </p>
          )}
          <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy || ticked.size === 0} onClick={tidy}>
            {ticked.size === 0 ? 'Tick the series to tidy' : `Tidy ${plural(ticked.size, 'series', 'series')}`}
          </button>
        </>
      )}
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
    </div>
  )
}
