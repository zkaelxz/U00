// Settings > Watch folder: audio and video files dropped into one folder on the Baihe PC become titles.
import { useEffect, useState } from 'react'

import { getInbox, setInbox, type InboxState } from '../../api/inbox'
import { listAllSeries, type SeriesListItem } from '../../api/series'
import { Card } from '../../components/Card'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { Toggle } from '../../components/Toggle'
import { useLoad } from '../../hooks/useLoad'

const REFRESH_MS = 15000
// Module level: useLoad reruns whenever the function it is given changes.
const loadSeries = () => listAllSeries().then((r) => r.items)

export function Form({ state, series, onSaved }: { state: InboxState; series: SeriesListItem[]; onSaved: (s: InboxState) => void }) {
  const [on, setOn] = useState(state.on)
  const [path, setPath] = useState('')
  const [language, setLanguage] = useState<InboxState['source_language']>(state.source_language)
  const [seriesId, setSeriesId] = useState(state.series_id == null ? '' : String(state.series_id))
  const [move, setMove] = useState(state.move)
  const [error, setError] = useState<unknown>(null)

  // Every control saves by itself: a switch or choice as it changes, the folder on Enter or when focus leaves it.
  const save = (over: Partial<{ on: boolean; language: InboxState['source_language']; seriesId: string; move: boolean }> = {}) => {
    const next = { on, language, seriesId, move, ...over }
        setError(null)
    setInbox({ on: next.on, path, source_language: next.language, series_id: next.seriesId ? Number(next.seriesId) : null, move: next.move }).then(
      (s) => { setPath(''); onSaved(s) },
      (e: unknown) => {
        // A switch or choice springs back to what the PC still has.
        setError(e)
        setOn(state.on)
        setLanguage(state.source_language)
        setSeriesId(state.series_id == null ? '' : String(state.series_id))
        setMove(state.move)
      },
    )
  }

  return (
    <>
      <p className="muted">
        When this is on, an audio or video file you drop into the folder becomes a title and its Transcribe goes on the
        Jobs queue, which starts by itself unless it is paused, set to start later, stopped after a failed item, or has another person's items waiting. In a series with auto-run on, the series' own run takes over
        instead, inside its spending ceiling. Files are taken only once they have stopped changing, so a copy in
        progress is left alone. Your originals are never deleted.
      </p>
      <Field label="Watch the folder">
        <Toggle checked={on} onChange={(v) => { setOn(v); save({ on: v }) }} />
      </Field>
      <Field label="Folder on the Baihe PC"
        help={state.folder_set ? `Saved folder: ${state.folder_name}. Press Enter to save a new one; leave blank to keep it.` : 'Full path, for example D:\\Inbox. Press Enter to save it.'}>
        <input type="text" value={path} onChange={(e) => setPath(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && path.trim()) save() }} />
      </Field>
      <Field label="Language of the audio">
        <select value={language} onChange={(e) => { const v = e.target.value as InboxState['source_language']; setLanguage(v); save({ language: v }) }}>
          <option value="ja">Japanese</option>
          <option value="zh">Chinese</option>
          <option value="ko">Korean</option>
        </select>
      </Field>
      <Field label="Add to series">
        <select value={seriesId} onChange={(e) => { setSeriesId(e.target.value); save({ seriesId: e.target.value }) }}>
          <option value="">None</option>
          {series.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select>
      </Field>
      <Field label="Move each file into a Done folder after it is added">
        <Toggle checked={move} onChange={(v) => { setMove(v); save({ move: v }) }} />
      </Field>
      {state.message && <p role="status" data-testid="inbox-message">{state.message}</p>}
      {state.imported > 0 && <p className="muted">{state.imported} added since the app started.</p>}
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
    </>
  )
}

export function InboxCard() {
  const [reloadKey, setReloadKey] = useState(0)
  const state = useLoad(getInbox, reloadKey)
  const list = useLoad(loadSeries, 0)
  const [latest, setLatest] = useState<InboxState | null>(null)
  const current = latest ?? state.data
  useEffect(() => {
    // Imports happen on the server, so the last result appears without a click.
    const t = window.setInterval(() => { setLatest(null); setReloadKey((k) => k + 1) }, REFRESH_MS)
    return () => window.clearInterval(t)
  }, [])
  return (
    <Card title="Watch folder">
      <ErrorBanner error={state.error} />
      {!current && !state.error && <p className="muted">Loading…</p>}
      {current && <Form key={`${current.on}-${current.folder_name}`} state={current} series={list.data ?? []} onSaved={setLatest} />}
    </Card>
  )
}
