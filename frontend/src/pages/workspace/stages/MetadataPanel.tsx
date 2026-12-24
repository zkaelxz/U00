import { useEffect, useRef, useState } from 'react'

import { updateDramaMetadata } from '../../../api/library'
import { applyTrack, previewTrack, readPictureTrack } from '../../../api/subtitleImport'
import { useJob, useJobRun } from '../../../hooks/useJob'
import { useHolds } from '../../../hooks/useHolds'
import { isComicType } from '../../comic/comicLogic'
import { analyzeMedia, applyMetadata, listPlatforms, suggestMetadata } from '../../../api/metadata'
import { ErrorBanner } from '../../../components/ErrorBanner'
import { Field } from '../../../components/Field'
import { humanize } from '../../../components/labels'
import { Section } from '../../../components/Section'
import { buttonClass } from '../../../components/uiClasses'
import { MEDIA_TYPES } from '../../libraryForm'
import { browserStorage, usePersistedState, writePref } from '../../../hooks/usePersistedState'
import { writeSectionOpen } from '../../../components/sectionStorage'
import { wantsAutofill, withoutAutofill } from '../../libraryParity/libraryParity'
import type { KnownPlatform, MediaAnalysis } from '../../../types/workspace'
import {
  acceptedFields,
  analysisDetails,
  analysisSummary,
  autofillRequest,
  contentTypeSuggestion,
  defaultSelection,
  pipelineSteps,
  suggestionRows,
  trackName,
  type SuggestionRow,
} from '../metadataForm'
import { confirmLabel, fileSummary, impactLine, needsConfirm } from './subtitleImportModel'
import type { SubtitleImportPreview } from '../../../types/subtitleImport'
import { useStage } from '../StageContext'
import { ResearchPanel } from './ResearchPanel'
import './preamble.css'

// "Known official platforms" (inventory P04): where a listing page usually
// lives. Loaded the first time it is opened.
function KnownPlatforms() {
  const [items, setItems] = useState<KnownPlatform[] | null>(null)
  const [failed, setFailed] = useState(false)
  const load = (open: boolean) => {
    if (!open || items) return
    listPlatforms().then(setItems, () => setFailed(true))
  }
  return (
    <details className="known-platforms" onToggle={(e) => load((e.currentTarget as HTMLDetailsElement).open)}>
      <summary>Known official platforms</summary>
      {failed && <p className="muted">Couldn't load the list.</p>}
      {!failed && !items && <p className="muted">Loading…</p>}
      {items && (
        <ul aria-label="Known official platforms">
          {items.map((p) => (
            <li key={p.url}>
              <a href={p.url} target="_blank" rel="noopener noreferrer">{p.name}</a>
              {p.content_types?.length ? (
                <span className="muted"> · {p.content_types.map((t) => humanize('mediaType', t)).join(', ')}</span>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </details>
  )
}

function AutofillBody({ arrived }: { arrived: boolean }) {
  const { dramaId, drama, refetchDrama } = useStage()
  const [url, setUrl] = useState('')
  const [text, setText] = useState('')
  const [rows, setRows] = useState<SuggestionRow[] | null>(null)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const urlInput = useRef<HTMLInputElement>(null)
  useEffect(() => {
    if (!arrived) return
    window.history.replaceState(null, '', withoutAutofill(window.location.hash))
    urlInput.current?.scrollIntoView({ block: 'center' })
    urlInput.current?.focus()
  }, [arrived])

  const req = autofillRequest(url, text)
  const problem = url.trim() && text.trim() ? 'Use either a URL or pasted text, not both.' : null

  const suggest = () => {
    if (!req) return
    setBusy(true)
    setNotice(null)
    suggestMetadata(dramaId, req).then(
      (r) => {
        const next = suggestionRows(r.suggestion, drama)
        setError(null)
        setRows(next)
        setSelected(defaultSelection(next))
        if (!next.length) setNotice('No metadata found.')
        setBusy(false)
      },
      (e: unknown) => {
        setError(e)
        setBusy(false)
      },
    )
  }

  const apply = () => {
    if (!rows) return
    applyMetadata(dramaId, acceptedFields(rows, selected)).then(
      () => {
        setError(null)
        setRows(null)
        setNotice('Metadata updated.')
        refetchDrama()
      },
      setError,
    )
  }

  const toggle = (key: string) =>
    setSelected((s) => {
      const n = new Set(s)
      if (!n.delete(key)) n.add(key)
      return n
    })

  return (
        <div className="source-panel">
          <Field label="Listing URL" help="A public http(s) page. Nothing is saved until you accept the suggestions.">
            <input ref={urlInput} type="url" value={url} onChange={(e) => setUrl(e.target.value)} />
          </Field>
          <KnownPlatforms />
          <Field label="Or paste page text" help="Use this when the page needs a login or JavaScript.">
            <textarea rows={3} value={text} onChange={(e) => setText(e.target.value)} />
          </Field>
          {problem && <p className="error" role="alert">{problem}</p>}
          <div>
            <button type="button" disabled={!req || busy} onClick={suggest}>
              Auto-fill
            </button>
          </div>
          {rows && rows.length > 0 && (
            <>
              <ul className="source-suggestions" aria-label="Suggested metadata">
                {rows.map((r) => (
                  <li key={r.key}>
                    <label className="check">
                      <input
                        type="checkbox"
                        checked={selected.has(r.key)}
                        disabled={r.same}
                        onChange={() => toggle(r.key)}
                      />
                      <span>
                        <strong>{r.label}:</strong> {r.suggested}
                        {r.same && <span className="muted"> (already set)</span>}
                        {r.conflict && <span className="muted"> (replaces: {r.current})</span>}
                      </span>
                    </label>
                  </li>
                ))}
              </ul>
              <div className="source-file">
                <button type="button" disabled={!Object.keys(acceptedFields(rows, selected)).length} onClick={apply}>
                  Apply selected
                </button>
                <button type="button" onClick={() => setRows(null)}>
                  Ignore
                </button>
              </div>
            </>
          )}
          {notice && <p role="status">{notice}</p>}
          <ErrorBanner error={error} onDismiss={() => setError(null)} />
        </div>
  )
}

// A picture track (PGS, DVD) is read with OCR in a background job, which can take a while on a long video.
export function PictureTrackRead({ index, track }: { index: number; track: { codec: string; language: string | null } }) {
  const { dramaId, drama, refetchDrama } = useStage()
  const [jobId, setJobId, runKey] = useJobRun()
  const [confirmed, setConfirmed] = useState(false)
  const [starting, setStarting] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const { job, done, error: pollError } = useJob(jobId, { runKey, onDone: () => refetchDrama() })
  const hasLines = (drama.line_count ?? 0) > 0
  const running = starting || (jobId !== null && !done && !pollError)
  const start = () => {
    setStarting(true)
    readPictureTrack(dramaId, index, confirmed).then(
      (r) => { setError(null); setStarting(false); setJobId(r.job_id) },
      (e: unknown) => { setError(e); setStarting(false) },
    )
  }
  return (
    <div className="source-suggestion" data-testid={`picture-track-${index}`}>
      <p className="muted">
        {trackName(track)} is made of pictures. Baihe can read it with OCR (it may take a few minutes and can
        misread a character); caption times are accurate to about half a second.
      </p>
      {hasLines && (
        <label className="check">
          <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
          Replace the {drama.line_count} current lines (saved to history first). Notes and emotion tags on lines the
          track doesn't match are deleted, and Undo cannot bring them back.
        </label>
      )}
      <button
        type="button"
        className={buttonClass('secondary', 'sm')}
        disabled={running || (hasLines && !confirmed)}
        onClick={start}
      >
        Read {trackName(track)} track
      </button>
      {job && !done && !pollError && <p role="status">{job.message || 'Reading picture subtitles…'}</p>}
      {job && done && <p role="status">{job.outcome_message || 'Picture subtitles read. The previous text is saved to history.'}</p>}
      <ErrorBanner error={error ?? pollError} onDismiss={() => { setError(null); if (pollError) setJobId(null) }} describe={{ serverText: true }} />
    </div>
  )
}

// "Import this track" for a subtitle track inside the media file: reads it,
// shows what it would do, then writes it as the title's lines.
function TrackImport({ track }: { track: { index: number | null; codec: string; language: string | null; importable?: boolean; picture?: boolean } }) {
  const { dramaId, refetchDrama } = useStage()
  const canEdit = useHolds('lines.edit')
  const [preview, setPreview] = useState<SubtitleImportPreview | null>(null)
  const [confirmed, setConfirmed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState<string | null>(null)
  const [error, setError] = useState<unknown>(null)
  const index = track.index
  if (index === null) return null
  if (track.picture) return canEdit ? <PictureTrackRead index={index} track={track} /> : null
  if (!track.importable) return null
  if (!canEdit) return null
  const check = () => {
    setBusy(true)
    setDone(null)
    setConfirmed(false)
    previewTrack(dramaId, index).then(
      (p) => { setError(null); setPreview(p); setBusy(false) },
      (e: unknown) => { setError(e); setPreview(null); setBusy(false) },
    )
  }
  const confirmKind = preview ? needsConfirm(preview) : null
  const run = () => {
    setBusy(true)
    applyTrack(dramaId, index, confirmKind === 'replace' && confirmed).then(
      (r) => {
        setError(null)
        setPreview(null)
        setBusy(false)
        setDone(`Imported ${r.lines_written} line${r.lines_written === 1 ? '' : 's'}. The previous text is saved to history.`)
        refetchDrama()
      },
      (e: unknown) => { setError(e); setBusy(false) },
    )
  }
  return (
    <div className="source-suggestion" data-testid={`track-import-${index}`}>
      <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy} onClick={check}>
        Import {trackName(track)} track
      </button>
      {preview && (
        <>
          <p>{fileSummary(preview)}</p>
          <p>{impactLine(preview)}</p>
          {confirmKind === 'replace' && (
            <label className="check">
              <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
              {confirmLabel(preview)}
            </label>
          )}
          <button
            type="button"
            className={buttonClass('primary', 'sm')}
            disabled={busy || preview.blocking || !!preview.blocked_reason || (!!confirmKind && !confirmed)}
            onClick={run}
          >
            Import now
          </button>
        </>
      )}
      {done && <p role="status">{done}</p>}
      <ErrorBanner error={error} onDismiss={() => setError(null)} describe={{ serverText: true }} />
    </div>
  )
}

function AnalyzeBody({ hasMedia, onNeedMedia }: { hasMedia: boolean; onNeedMedia?: () => void }) {
  const { dramaId, drama, refetchDrama } = useStage()
  const [result, setResult] = useState<MediaAnalysis | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [applying, setApplying] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)

  const suggested = result ? contentTypeSuggestion(result, drama.media_type ?? null, MEDIA_TYPES) : null
  // Parity P05: "Use this content type" sets the drama's media type, nothing else.
  const applySuggestion = (mediaType: string) => {
    setApplying(true)
    updateDramaMetadata(dramaId, { media_type: mediaType }).then(
      () => {
        setApplying(false)
        setError(null)
        setNotice(`Media type set to ${humanize('mediaType', mediaType)}.`)
        refetchDrama()
      },
      (e: unknown) => {
        setApplying(false)
        setError(e)
      },
    )
  }

  const run = () => {
    setBusy(true)
    analyzeMedia(dramaId).then(
      (r) => {
        setError(null)
        setNotice(null)
        setResult(r)
        setBusy(false)
      },
      (e: unknown) => {
        setError(e)
        setBusy(false)
      },
    )
  }

  return (
        <div className="source-panel">
          {result && <p className="muted">{analysisSummary(result)}</p>}
          {hasMedia ? (
            <div>
              <button type="button" disabled={busy} onClick={run}>
                Analyze media
              </button>
            </div>
          ) : (
            <p className="muted source-needed">
              <span>Still needed: an audio or video file.</span>
              {onNeedMedia && (
                <button type="button" className={buttonClass('ghost', 'sm')} onClick={onNeedMedia}>
                  Choose a file
                </button>
              )}
            </p>
          )}
          {result && (
            <dl className="source-analysis" data-testid="analysis">
              {analysisDetails(result).map(([k, v]) => (
                <div key={k}>
                  <dt>{k}</dt>
                  <dd>{v}</dd>
                </div>
              ))}
            </dl>
          )}
          {result?.content_type_guess && (
            <div className="source-suggestion" data-testid="analysis-suggestion">
              <p>
                Likely content type: <strong>{humanize('mediaType', result.content_type_guess)}</strong>
                {result.content_type_reason ? ` (${result.content_type_reason})` : ''}.
              </p>
              {suggested ? (
                <button type="button" className={buttonClass('secondary', 'sm')} disabled={applying} onClick={() => applySuggestion(suggested)}>
                  Use this content type
                </button>
              ) : (
                result.content_type_guess === drama.media_type && <p className="muted">This title already uses it.</p>
              )}
            </div>
          )}
          {result && (result.subtitle_tracks ?? []).length > 0 && (
            <div data-testid="analysis-tracks">
              {(result.subtitle_tracks ?? []).map((t, i) => <TrackImport key={t.index ?? i} track={t} />)}
            </div>
          )}
          {result && (result.suggested_pipeline ?? []).length > 0 && (
            <div data-testid="analysis-pipeline">
              <p className="muted">Suggested steps (nothing runs until you start it):</p>
              <ol className="source-pipeline">
                {pipelineSteps(result).map((step) => <li key={step}>{step}</li>)}
              </ol>
            </div>
          )}
          {notice && <p role="status">{notice}</p>}
          <ErrorBanner error={error} onDismiss={() => setError(null)} />
        </div>
  )
}

type FillMode = 'page' | 'research' | 'audio'
const FILL_MODES: [FillMode, string][] = [
  ['page', 'From a page or text'],
  ['research', 'Research online'],
  ['audio', 'From the audio'],
]

/**
 * One "suggest, then apply" fold for the three ways to fill in details: a
 * listing page or pasted text, Gemini research, or analyzing the attached
 * media. Every mode stays mounted so a pending suggestion survives switching.
 */
export function FillInPanel({ hasMedia, onNeedMedia }: { hasMedia: boolean; onNeedMedia?: () => void }) {
  // Arriving from Library "Create + fill with AI" (?autofill=1) opens this fold
  // on the page mode before the Section and the mode read their remembered state.
  const [arrived] = useState(() => {
    const want = wantsAutofill(window.location.hash)
    if (want) {
      try {
        writeSectionOpen(browserStorage(), 'source.fillin', true)
        writePref(browserStorage(), 'source.fillin.mode', 'page')
      } catch {
        // storage unavailable: defaultOpen still opens the fold
      }
    }
    return want
  })
  const [savedMode, setMode] = usePersistedState<FillMode>('source.fillin.mode', 'page')
  const { dramaId, drama } = useStage()
  // A comic has no audio to analyze, so it is offered only the page and research modes.
  const comic = isComicType(drama.media_type)
  // A page or research lookup reads a link and can spend on a paid engine, so it needs the link
  // right as well as the edit right that saves what it finds; otherwise only the free audio mode.
  const holdsEdit = useHolds('lines.edit')
  const holdsLink = useHolds('media.import_url')
  const canSave = holdsEdit && holdsLink
  const modes = FILL_MODES.filter(([m]) => (canSave ? !(comic && m === 'audio') : m === 'audio'))
  const mode = canSave ? (comic && savedMode === 'audio' ? 'page' : savedMode) : 'audio'
  if (comic && !canSave) return null
  return (
    <section className="panel" aria-label="Fill in details">
      <Section storageKey="source.fillin" defaultOpen={arrived} title="Fill in details" summary={canSave ? (comic ? 'From a page or online research' : 'From a page, online research or the audio') : 'From the audio'}>
        <div className="source-panel">
          <div className="segmented fill-in-modes" role="radiogroup" aria-label="Fill in from">
            {modes.map(([m, label]) => (
              <label key={m} className={m === mode ? 'segmented-on' : undefined}>
                <input type="radio" name={`fill-in-${dramaId}`} checked={m === mode} onChange={() => setMode(m)} />
                {label}
              </label>
            ))}
          </div>
          {canSave && (
            <>
              <div hidden={mode !== 'page'}>
                <AutofillBody arrived={arrived} />
              </div>
              <div hidden={mode !== 'research'}>
                <ResearchPanel />
              </div>
            </>
          )}
          {!comic && (
            <div hidden={mode !== 'audio'}>
              <AnalyzeBody hasMedia={hasMedia} onNeedMedia={onNeedMedia} />
            </div>
          )}
        </div>
      </Section>
    </section>
  )
}
