import { useEffect, useRef, useState } from 'react'

import { cancelJob } from '../../../../api/jobs'
import { useCancelsAnyJob } from '../../../../hooks/useSession'
import { applyRetranscribeLines, getCompareOptions, getRetranscribeLinesResult, startRetranscribeLines } from '../../../../api/workspace'
import { Field } from '../../../../components/Field'
import { languageLabel } from '../../../../labels'
import { whisperExclusionReason } from '../../sourceForm'
import type { CompareOptions } from '../../../../types/workspace'
import { ErrorBanner } from '../../../../components/ErrorBanner'
import { Section } from '../../../../components/Section'
import { CHANGE_FOLDS } from './reviewToolsTabs'
import { useJob, useJobRun } from '../../../../hooks/useJob'
import { useStoredRun } from '../../../../hooks/useStoredRun'
import { isTerminalStatus, cancelHint, offersCancel } from '../../../../types/jobs'
import type { RetranscribeManyResult } from '../../../../types/workspace'
import { useLineSelectionContext } from './useLineSelectionContext'
import { afterLinesWrite, beforeLinesWrite } from './linesController'
import {
  applyItems, applyNote, failureSummary, fillBlankLines, fillNote, retranscribeLinesOutcome, retranscribeLinesProblem,
} from './retranscribeLinesLogic'
import { retranscribeJobId } from './retranscribeLogic'
import { buttonClass } from '../../../../components/uiClasses'
import { NeedsInstall } from '../../../readiness/NeedsInstall'
import { useAudioToolNeed } from '../../../readiness/useAudioToolNeed'
import { useTitleTextLang } from '../../StageContext'

// Opens the section; with lineIds it also starts the run on exactly those lines
// ("Transcribe this gap", "Add line and transcribe"), without lineIds the section
// just shows the ticked lines. `seq` makes each request distinct. `fill` writes
// what was heard into those lines while they are still blank and untouched.
export interface RetranscribeRequest {
  seq: number
  lineIds: number[] | null
  fill?: boolean
}

// Re-hears the ticked lines' own audio windows in one background job (one model
// load, the title's full-transcribe settings, Fast mode off) and lists what it
// heard next to what is there now. Nothing is written until "Apply selected":
// the server then replaces the source text of those lines that are unchanged
// since the run, keeps their English but flags it "Source changed", and takes
// a history snapshot first.
export function RetranscribeLines({
  dramaId,
  jobRunning,
  onChanged,
  request,
  onRequestHandled,
}: {
  dramaId: number
  jobRunning: boolean
  onChanged: () => void
  request?: RetranscribeRequest | null
  onRequestHandled?: (seq: number) => void
}) {
  const textLang = useTitleTextLang()
  const { selectedIds, selectMany } = useLineSelectionContext()
  const panelRef = useRef<HTMLDivElement>(null)
  const [sectionSignal, setSectionSignal] = useState(0)
  const [error, setError] = useState<unknown>(null)
  const [starting, setStarting] = useState(false)
  const [applying, setApplying] = useState(false)
  const [jobId, setJobId, runKey, adoptJob] = useJobRun()
  const [result, setResult] = useState<RetranscribeManyResult | null>(null)
  const [checked, setChecked] = useState<ReadonlySet<number>>(new Set())
  // Whether the run now going was started to fill its lines; set only once the
  // start is accepted, so a refused start can't mark the run already going.
  const fillRun = useRef(false)
  // The run a late reply belongs to: a newer run's panel must not show it.
  const currentRun = useRef(runKey)
  useEffect(() => {
    currentRun.current = runKey
  }, [runKey])
  // Proposals not applied before the page was left are still on the server, and a run left going keeps going.
  useStoredRun({
    dramaId,
    kind: 'retranscribe-lines',
    jobIds: [retranscribeJobId(dramaId)],
    adopt: adoptJob,
    fetchResult: (id) => getRetranscribeLinesResult(id),
    onResult: (r) => {
      setResult((cur) => cur ?? r)
      setChecked((cur) => (cur.size ? cur : new Set(r.proposals.map((p) => p.line_id))))
    },
    onError: setError,
    draftShape: {},
  })
  // '' means the title's saved model / each line's own language.
  const [size, setSize] = useState('')
  const [language, setLanguage] = useState('')
  // Hears blank gap lines with the second engine instead of Whisper; off on every visit.
  const [secondEngine, setSecondEngine] = useState(false)
  const [options, setOptions] = useState<CompareOptions | null>(null)
  useEffect(() => {
    getCompareOptions(dramaId).then(setOptions, () => undefined)
  }, [dramaId])
  const [failure, setFailure] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)

  const anyJob = useCancelsAnyJob()
  const { job, error: pollError } = useJob(jobId, {
    runKey,
    onDone: (j) => {
      if (typeof j.result?.line_id === 'number') {
        setJobId(null) // the one-line run's record: not ours to show
        return
      }
      const o = retranscribeLinesOutcome(j)
      if (o.kind === 'none') {
        setFailure(o.text)
        return
      }
      const fill = fillRun.current
      fillRun.current = false
      const run = runKey
      getRetranscribeLinesResult(dramaId).then((r) => {
        if (currentRun.current !== run) return
        if (fill) fillLines(r, run)
        else showProposals(r)
      }, setError)
    },
  })

  const showProposals = (r: RetranscribeManyResult, leaveUnticked: ReadonlySet<number> = new Set()) => {
    setResult(r)
    setChecked(new Set(r.proposals.map((p) => p.line_id).filter((id) => !leaveUnticked.has(id))))
  }

  // What could not be filled stays listed, unticked where the reviewer edited
  // the line meanwhile (applying it would be refused anyway).
  const fillLines = (r: RetranscribeManyResult, run: number) => {
    const numbers = new Map(r.proposals.map((p) => [p.line_id, p.number]))
    fillBlankLines(r.proposals, {
      beforeWrite: (ids) => beforeLinesWrite(dramaId, ids),
      apply: (items) => applyRetranscribeLines(dramaId, { job_id: r.job_id, items }),
      afterWrite: (ids) => afterLinesWrite(dramaId, ids, true),
    }).then(
      (o) => {
        if (o.kind === 'applied' && o.result.applied.length > 0) onChanged()
        if (currentRun.current !== run) return
        if (o.kind !== 'applied') {
          showProposals(r)
          if (o.kind === 'blocked') setNote(o.text)
          return
        }
        const done = new Set(o.result.applied)
        showProposals({ ...r, proposals: r.proposals.filter((p) => !done.has(p.line_id)) }, new Set(o.result.skipped))
        setNote(fillNote(o.result, numbers))
      },
      (e: unknown) => {
        if (currentRun.current !== run) return
        showProposals(r)
        setError(e)
      },
    )
  }

  const ours = typeof job?.result?.line_id !== 'number'
  const active = !!job && ours && !isTerminalStatus(job.status)
  const busy = starting || active || (!!jobId && !job && !pollError)

  const start = (ids: number[], fill = false) => {
    setError(null)
    setResult(null)
    setChecked(new Set())
    setFailure(null)
    setNote(null)
    setStarting(true)
    startRetranscribeLines(dramaId, {
      line_ids: ids,
      ...(secondEngine ? { engine: 'second' as const } : size ? { whisper_size: size } : {}),
      ...(language ? { language } : {}),
    })
      .then((r) => {
        fillRun.current = fill
        setJobId(r.job_id)
      }, setError)
      .finally(() => setStarting(false))
  }

  // Each request opens the section and brings it into view; the run starts
  // once per request even if the effect runs again; the parent is told so a
  // remount (the fold collapsing and reopening) doesn't replay a finished request.
  const handled = useRef(0)
  useEffect(() => {
    if (!request || request.seq === handled.current) return
    handled.current = request.seq
    onRequestHandled?.(request.seq)
    setSectionSignal((n) => n + 1)
    panelRef.current?.scrollIntoView?.({ block: 'start' })
    if (request.lineIds) start(request.lineIds, !!request.fill)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [request])

  const need = useAudioToolNeed()
  const problem = retranscribeLinesProblem(selectedIds.length)
  const blocked = need?.reason ?? problem ?? (jobRunning && !busy ? 'Another job is running on this title. Try again when it finishes.' : null)
  const rows = result?.proposals ?? []
  const chosen = rows.filter((p) => checked.has(p.line_id))

  const toggle = (id: number) =>
    setChecked((cur) => {
      const next = new Set(cur)
      if (!next.delete(id)) next.add(id)
      return next
    })

  const apply = () => {
    if (!result || chosen.length === 0) return
    setError(null)
    setApplying(true)
    const translated = new Set(chosen.filter((p) => p.had_english).map((p) => p.line_id))
    applyRetranscribeLines(dramaId, { job_id: result.job_id, items: applyItems(rows, checked) })
      .then((r) => {
        const done = new Set(r.applied)
        setResult((cur) => (cur ? { ...cur, proposals: cur.proposals.filter((p) => !done.has(p.line_id)) } : cur))
        setChecked((cur) => new Set([...cur].filter((id) => !done.has(id))))
        setNote(applyNote(r, r.applied.filter((id) => translated.has(id)).length))
        // Ticked so "Retranslate selected" picks them up without hunting for them.
        if (r.applied.length > 0) selectMany(r.applied)
        onChanged()
      }, setError)
      .finally(() => setApplying(false))
  }

  const failed = result ? failureSummary(result.failures) : null

  return (
    <div ref={panelRef}>
      <Section group={CHANGE_FOLDS} storageKey="review.retranscribeLines" title="Re-transcribe selected lines" summary="Hears the ticked lines again; you choose which text to use" openSignal={sectionSignal}>
        <div className="compare-panel" data-testid="retranscribe-lines">
          <p className="muted">
            Runs speech recognition again on just the ticked lines’ audio, with this title’s transcribe settings, and
            shows what it heard next to what is there now. Nothing changes until you press “Apply selected”; a
            translated line keeps its English and is marked “Source changed”; applied lines are ticked so “Retranslate selected” can redo their English.
          </p>
          <p data-testid="retranscribe-lines-count">{selectedIds.length} line{selectedIds.length === 1 ? '' : 's'} ticked</p>
          {options && (
            <div className="compare-pair">
              <Field label="Model">
                <select value={size} onChange={(e) => setSize(e.target.value)} disabled={busy} data-testid="retranscribe-lines-model">
                  <option value="">Title’s model ({options.saved_whisper_size})</option>
                  {options.downloaded_whisper_sizes?.filter((m) => m !== options.saved_whisper_size).map((m) => {
                    const reason = whisperExclusionReason(options.whisper_exclusions, m, language || options.source_language)
                    return <option key={m} value={m} disabled={!!reason} title={reason ?? undefined}>{m}</option>
                  })}
                </select>
              </Field>
              <Field label="Language">
                <select value={language} onChange={(e) => setLanguage(e.target.value)} disabled={busy} data-testid="retranscribe-lines-language">
                  <option value="">Each line’s own</option>
                  {['zh', 'ja', 'ko', 'id', 'th'].map((l) => <option key={l} value={l}>{languageLabel(l)}</option>)}
                </select>
              </Field>
            </div>
          )}
          <label className="check">
            <input type="checkbox" checked={secondEngine} onChange={(e) => setSecondEngine(e.target.checked)} disabled={busy} data-testid="retranscribe-lines-second-engine" />
            Use the second engine (Cohere Transcribe 2.0) for blank gap lines
          </label>
          {secondEngine && (
            <p className="muted" data-testid="retranscribe-lines-second-engine-note">
              For lines added by “Transcribe this gap” that Whisper left empty. It hears more quiet speech but can repeat
              or invent words, so it only fills blank lines, shows its text here for you to tick, and the lines stay
              flagged “check the text”. Needs transformers 5.27 or newer and a one-time download of about 4.5 GB.
            </p>
          )}
          <div className="review-actions">
            <button type="button" onClick={() => start(selectedIds)} disabled={busy || applying || !!blocked}>
              {busy ? 'Re-transcribing…' : 'Re-transcribe selected'}
            </button>
            {active && job && offersCancel(job, anyJob) && <button type="button" className={buttonClass('secondary', 'sm')} title={cancelHint(job.job_id)} onClick={() => cancelJob(job.job_id).catch(setError)}>Cancel</button>}
          </div>
          {need ? <NeedsInstall need={need} /> : blocked && !busy && <p className="muted" data-testid="retranscribe-lines-blocked">{blocked}</p>}
          <ErrorBanner error={error ?? pollError} onDismiss={() => setError(null)} />
          {active && job && (
            <p className="muted" data-testid="retranscribe-lines-progress">
              {job.progress !== null && <progress value={job.progress} max={1} aria-label="Re-transcribe progress" />}{' '}
              {job.status === 'queued' ? 'Waiting for the GPU…' : job.message || 'Working…'}
            </p>
          )}
          {failure && <p className="error" role="alert" data-testid="retranscribe-lines-failure">{failure}</p>}
          {note && <p className="muted" role="status" data-testid="retranscribe-lines-note">{note}</p>}
          {result && (
            <div data-testid="retranscribe-lines-results">
              {result.device_notice && <p className="muted" role="status">{result.device_notice}</p>}
              {result.engine === 'second' && <p className="muted" role="status" data-testid="retranscribe-lines-second-engine-result">Heard by the second engine: check each line against the audio before applying it.</p>}
              {failed && <p className="muted" data-testid="retranscribe-lines-failed">Nothing to propose for: {failed}.</p>}
              {result.unchanged_count > 0 && (
                <p className="muted">{result.unchanged_count} line{result.unchanged_count === 1 ? '' : 's'} heard the same text.</p>
              )}
              {result.truncated && <p className="muted" role="status">Some proposals were left out to keep memory use down. Run the rest again.</p>}
              {rows.length === 0 && !note && <p className="muted">No line’s text needs to change.</p>}
              {rows.length > 0 && (
                <>
                  <div className="review-actions">
                    <button type="button" onClick={apply} disabled={applying || chosen.length === 0}>
                      Apply selected ({chosen.length})
                    </button>
                    <button type="button" onClick={() => setChecked(new Set(rows.map((p) => p.line_id)))} disabled={applying}>Select all</button>
                    <button type="button" onClick={() => setChecked(new Set())} disabled={applying}>Select none</button>
                  </div>
                  <div className="table-scroll">
                    <table className="compare-table" data-testid="retranscribe-lines-table">
                      <thead>
                        <tr>
                          <th scope="col">Use</th>
                          <th scope="col">#</th>
                          <th scope="col">Now</th>
                          <th scope="col">Heard</th>
                        </tr>
                      </thead>
                      <tbody>
                        {rows.map((p) => (
                          <tr key={p.line_id} data-testid="retranscribe-lines-row">
                            <td className="compare-use">
                              <input
                                type="checkbox"
                                checked={checked.has(p.line_id)}
                                onChange={() => toggle(p.line_id)}
                                disabled={applying}
                                aria-label={`Use the new text for line #${p.number}`}
                              />
                            </td>
                            <td data-label="Line">{p.number}</td>
                            <td lang={textLang} data-label="Now">{p.base_zh || <span className="muted">(empty)</span>}</td>
                            <td lang={textLang} data-label="Heard">
                              {p.proposed_zh}
                              {p.had_english && <span className="muted"> · keeps its English, marked Source changed</span>}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </div>
          )}
        </div>
      </Section>
    </div>
  )
}
