import { useEffect, useState, type ReactNode } from 'react'

import {
  compareVersions,
  getCoverage,
  getPacingFlags,
  getSourceChanged,
  getTendencies,
  keepEnglish,
  listNotes,
  listVersions,
  notesMarkdownUrl,
} from '../../../../api/review'
import { getTranslateConfig, startSourceChangedRun } from '../../../../api/translateStage'
import { ConfirmButton } from '../../../../components/ConfirmButton'
import { ErrorBanner } from '../../../../components/ErrorBanner'
import { isForbidden, LINES_READ_FORBIDDEN } from '../../../../components/errorMessages'
import { Field } from '../../../../components/Field'
import { Section } from '../../../../components/Section'
import { CHANGE_FOLDS } from './reviewToolsTabs'
import { buttonClass } from '../../../../components/uiClasses'
import { useJob, useJobRun } from '../../../../hooks/useJob'
import { lineNumber } from '../../../../lineNumber'
import { isTerminalStatus } from '../../../../types/jobs'
import type { Coverage, Pacing, ShortenResult, SourceChanged, Tendencies, VersionCompare, VersionItem } from '../../../../types/review'
import { JobPanel } from '../JobPanel'
import { checkedStayText, retranslateBody, sourceChangedText } from '../sourceChanged'
import { FindingList } from './FindingList'
import { ShortenOverlong, TOO_LONG } from './ShortenOverlong'
import { coverageGroups, pacingFindings, pacingKindCounts, pacingKindLabel, type GoToLine } from './reviewResults'
import { useTitleTextLang } from '../../StageContext'

interface Props {
  dramaId: number
  reloads: number
  onGoTo: GoToLine
  onChanged: () => void
  jobRunning: boolean
  // Without lines nothing is fetched and no check is shown.
  enabled: boolean
  render: (parts: CheckParts) => ReactNode
}

interface CheckParts {
  coverage: ReactNode
  // Gaps, untranslated lines, pacing problems and changed-source lines: the
  // badge on the group that holds Coverage, and 0 when it has nothing to show.
  coverageCount: number
  shorten: ReactNode
  history: ReactNode
}

interface Checks {
  coverage: Coverage | null
  pacing: Pacing | null
  tendencies: Tendencies | null
  versions: VersionItem[]
  noteCount: number
  sourceChanged: SourceChanged | null
}

const EMPTY: Checks = { coverage: null, pacing: null, tendencies: null, versions: [], noteCount: 0, sourceChanged: null }

// Small read-only checks, each a folded Section that only appears when it
// has something to show: coverage and pacing, edit tendencies, a version
// compare and the notes-as-Markdown link. They are handed to `render` as
// three groups so the stage can place each in its own fold. Refetched after every save; one
// failed request does not hide the others. The pacing list can shorten its
// overlong lines with AI (the only write here).
export function ReviewChecks({ dramaId, reloads, onGoTo, onChanged, jobRunning, enabled, render }: Props) {
  const [checks, setChecks] = useState<Checks>(EMPTY)
  const [error, setError] = useState<unknown>(null)
  const [shortened, setShortened] = useState<ShortenResult | null>(null)

  // Drop what was shown the moment the checks are switched off.
  const [wasEnabled, setWasEnabled] = useState(enabled)
  if (wasEnabled !== enabled) {
    setWasEnabled(enabled)
    if (!enabled) {
      setChecks(EMPTY)
      setError(null)
    }
  }

  useEffect(() => {
    if (!enabled) return
    let cancelled = false
    void Promise.allSettled([
      getCoverage(dramaId),
      getPacingFlags(dramaId),
      getTendencies(dramaId),
      listVersions(dramaId),
      listNotes(dramaId),
      getSourceChanged(dramaId),
    ]).then(([coverage, pacing, tendencies, versions, notes, sourceChanged]) => {
      if (cancelled) return
      const failed = [coverage, pacing, tendencies, versions, notes, sourceChanged].find((r) => r.status === 'rejected')
      setError(failed && failed.status === 'rejected' ? failed.reason : null)
      setChecks((prev) => ({
        coverage: coverage.status === 'fulfilled' ? coverage.value : prev.coverage,
        pacing: pacing.status === 'fulfilled' ? pacing.value : prev.pacing,
        tendencies: tendencies.status === 'fulfilled' ? tendencies.value : prev.tendencies,
        versions: versions.status === 'fulfilled' ? versions.value : prev.versions,
        noteCount: notes.status === 'fulfilled' ? notes.value.length : prev.noteCount,
        sourceChanged: sourceChanged.status === 'fulfilled' ? sourceChanged.value : prev.sourceChanged,
      }))
    })
    return () => {
      cancelled = true
    }
  }, [dramaId, reloads, enabled])

  const { coverage, pacing, tendencies, versions, noteCount, sourceChanged } = checks
  const coverageCount = (coverage ? coverageGroups(coverage).reduce((n, g) => n + g.items.length, 0) : 0) + (pacing?.flags.length ?? 0) + (sourceChanged?.count ?? 0)
  const tooLong = pacing?.flags.filter((f) => f.issue === TOO_LONG).length ?? 0
  return (
    <>
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
      {render({
        coverageCount,
        coverage: (
          <>
            <SourceChangedSection dramaId={dramaId} data={sourceChanged} jobRunning={jobRunning} onChanged={onChanged} />
            <CoverageSection coverage={coverage} pacing={pacing} onGoTo={onGoTo} />
          </>
        ),
        shorten:
          tooLong > 0 || shortened !== null ? (
            <Section group={CHANGE_FOLDS} storageKey="review.shorten" title="Shorten overlong" count={tooLong} summary="Rewrite lines too long for their time slot">
              <ShortenOverlong
                dramaId={dramaId}
                count={tooLong}
                jobRunning={jobRunning}
                onChanged={onChanged}
                result={shortened}
                setResult={setShortened}
              />
            </Section>
          ) : null,
        history: (
          <>
            {tendencies && <TendenciesSection t={tendencies} />}
            {versions.length >= 2 && <CompareSection key={versions.map((v) => v.id).join(',')} dramaId={dramaId} versions={versions} />}
            {noteCount > 0 && (
              <Section storageKey="review.notesExport" title="Notes export" count={noteCount} summary="Markdown">
                <a href={notesMarkdownUrl(dramaId)} target="_blank" rel="noreferrer" className="review-jump" data-testid="notes-markdown">
                  Notes (.md)
                </a>
              </Section>
            )}
          </>
        ),
      })}
    </>
  )
}

const plural = (n: number) => `${n} line${n === 1 ? '' : 's'}`

// Lines whose source text changed after they were translated keep their English
// until the user picks: retranslate exactly those lines with the Translate
// stage's starting options, or keep the English (two-step, it clears the flags).
function SourceChangedSection({ dramaId, data, jobRunning, onChanged }: {
  dramaId: number
  data: SourceChanged | null
  jobRunning: boolean
  onChanged: () => void
}) {
  const [error, setError] = useState<unknown>(null)
  const [pending, setPending] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  const [jobId, setJobId, runKey] = useJobRun()
  const { job, error: pollError } = useJob(jobId, { runKey, onDone: onChanged })

  const running = !!jobId && (!job || !isTerminalStatus(job.status)) && !pollError
  const count = data?.count ?? 0
  if (count === 0 && !jobId && !error) return null
  const checked = data?.checked_count ?? 0
  const ids = data?.line_ids ?? []
  const blocked = pending || running || jobRunning || count === 0

  const retranslate = () => {
    setError(null)
    setNote(null)
    setPending(true)
    getTranslateConfig(dramaId)
      .then((c) => startSourceChangedRun(dramaId, retranslateBody(c, ids)))
      .then((r) => {
        setJobId(r.job_id)
        setNote(`Retranslating ${plural(r.line_ids.length)} with ${r.engine}.`)
      }, setError)
      .finally(() => setPending(false))
  }
  const keepAll = () => {
    setError(null)
    setNote(null)
    setPending(true)
    keepEnglish(dramaId, ids)
      .then((r) => {
        setNote(`Kept the English on ${plural(r.cleared)}.`)
        onChanged()
      }, setError)
      .finally(() => setPending(false))
  }

  return (
    <Section storageKey="review.sourceChanged" title="Source changed" count={count} summary="English may not match the new source text">
      <div data-testid="source-changed">
        <ErrorBanner error={error} onDismiss={() => setError(null)} />
        {count > 0 && <p data-testid="source-changed-count">{sourceChangedText(count)}.</p>}
        {checked > 0 && <p className="muted" data-testid="source-changed-checked">{checkedStayText(count, checked)}</p>}
        <div className="review-actions">
          <button type="button" className={buttonClass('primary', 'sm')} onClick={retranslate} disabled={blocked || checked === count}>
            Retranslate these
          </button>
          <ConfirmButton
            name={`the English on ${plural(count)}`}
            label="Keep English for all…"
            confirmLabel={`Confirm: keep the English on ${plural(count)}`}
            verb="keep"
            tone="primary"
            busy={pending}
            disabled={blocked}
            onConfirm={keepAll}
          />
        </div>
        {jobRunning && !running && <p className="muted">Another job is running on this title. Try again when it finishes.</p>}
        {note && <p className="muted" role="status">{note}</p>}
        {jobId && <JobPanel jobId={jobId} job={job} pollError={pollError} />}
      </div>
    </Section>
  )
}

function CoverageSection({ coverage, pacing, onGoTo }: {
  coverage: Coverage | null
  pacing: Pacing | null
  onGoTo: GoToLine
}) {
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set())
  const groups = coverage ? coverageGroups(coverage) : []
  const kinds = pacing ? pacingKindCounts(pacing.flags) : []
  const pace = pacing ? pacingFindings(pacing.flags, hidden) : []
  const paceTotal = pacing?.flags.length ?? 0
  const total = groups.reduce((n, g) => n + g.items.length, 0) + paceTotal
  if (total === 0) return null
  const summary = [...groups.map((g) => `${g.title} ${g.items.length}`), ...(paceTotal ? [`Pacing ${paceTotal}`] : [])]
  const toggle = (issue: string) =>
    setHidden((prev) => {
      const next = new Set(prev)
      if (!next.delete(issue)) next.add(issue)
      return next
    })
  return (
    <Section storageKey="review.coverage" title="Coverage and pacing" count={total} summary={summary.join(' · ')}>
      {groups.map((g) => (
        <div key={g.title}>
          <h2 className="subhead">{g.title}</h2>
          <p className="muted review-hint-text">{g.hint}</p>
          <FindingList items={g.items} onGoTo={onGoTo} />
        </div>
      ))}
      {paceTotal > 0 && (
        <div>
          <h2 className="subhead">Pacing</h2>
          <p className="muted review-hint-text">The translation is a poor fit for the line's time slot, worst first.</p>
          <div role="group" aria-label="Pacing kinds" className="review-kinds">
            {kinds.map((k) => (
              <button
                key={k.issue}
                type="button"
                className={buttonClass('ghost', 'sm')}
                aria-pressed={!hidden.has(k.issue)}
                onClick={() => toggle(k.issue)}
              >
                {hidden.has(k.issue) ? 'Show' : 'Hide'} {pacingKindLabel(k.issue).toLowerCase()} ({k.count})
              </button>
            ))}
          </div>
          <FindingList items={pace} onGoTo={onGoTo} testId="pacing-list" />
        </div>
      )}
    </Section>
  )
}

function TendenciesSection({ t }: { t: Tendencies }) {
  const s = t.tendencies
  if (s.total === 0 && !t.profile) return null
  const delta = s.avg_word_delta
  return (
    <Section
      storageKey="review.tendencies"
      title="Edit tendencies"
      count={s.total}
      summary={`${s.shortened} shortened · ${s.expanded} expanded · ${s.rephrased} rephrased`}
    >
      {s.total > 0 && (
        <p data-testid="tendency-stats">
          {s.total} of your edits: {s.shortened} shortened, {s.expanded} expanded, {s.rephrased} rephrased. Average
          change {delta > 0 ? '+' : ''}
          {delta.toFixed(1)} words per line.
        </p>
      )}
      {t.profile && (
        <>
          <h2 className="subhead">Learned style ({t.scope.startsWith('series:') ? 'this series' : 'all titles'})</h2>
          {t.profile.summary && <p>{t.profile.summary}</p>}
          <ul>
            {t.profile.preferences.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
          <p className="muted">
            From {t.profile.sample_count} edits{t.profile.updated_at ? ` · ${t.profile.updated_at}` : ''}
          </p>
        </>
      )}
    </Section>
  )
}

const versionName = (v: { id: number; label: string | null }) => v.label || `Version ${v.id}`

// Pick two saved translations and list the lines whose English differs. The
// line numbers are those saved with the versions, so they are shown, not
// opened.
function CompareSection({ dramaId, versions }: { dramaId: number; versions: VersionItem[] }) {
  const [pair, setPair] = useState<[number, number]>([versions[1].id, versions[0].id])
  const name = (id: number) => {
    const v = versions.find((x) => x.id === id)
    return v ? versionName(v) : `Version ${id}`
  }
  return (
    <Section storageKey="review.compare" title="Compare versions" count={versions.length} summary={`${name(pair[0])} → ${name(pair[1])}`}>
      <CompareVersions dramaId={dramaId} versions={versions} onPick={(l, r) => setPair([l, r])} />
    </Section>
  )
}

/** Two of a title's saved translations side by side: the lines whose English differs. Needs two versions or more. */
export function CompareVersions({ dramaId, versions, onPick }: { dramaId: number; versions: VersionItem[]; onPick?: (left: number, right: number) => void }) {
  const textLang = useTitleTextLang()
  const [left, setLeft] = useState(versions[1].id)
  const [right, setRight] = useState(versions[0].id)
  const [result, setResult] = useState<VersionCompare | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)

  const run = () => {
    setBusy(true)
    compareVersions(dramaId, left, right)
      .then(
        (r) => {
          setError(null)
          // A reply for another pair (the selects are locked while busy; belt and braces).
          if (r.left.id === left && r.right.id === right) setResult(r)
        },
        setError,
      )
      .finally(() => setBusy(false))
  }
  const options = versions.map((v) => (
    <option key={v.id} value={v.id}>
      {versionName(v)}
      {v.is_active ? ' (active)' : ''}
    </option>
  ))
  return (
    <>
      <div className="review-edit-row review-compare-pick">
        <Field label="Older">
          <select value={left} disabled={busy} onChange={(e) => { setLeft(Number(e.target.value)); onPick?.(Number(e.target.value), right); setResult(null) }}>{options}</select>
        </Field>
        <Field label="Newer">
          <select value={right} disabled={busy} onChange={(e) => { setRight(Number(e.target.value)); onPick?.(left, Number(e.target.value)); setResult(null) }}>{options}</select>
        </Field>
      </div>
      <div className="review-actions">
        <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy || left === right} onClick={run}>
          {busy ? 'Comparing…' : 'Show differences'}
        </button>
        {left === right && <span className="muted">Pick two different versions.</span>}
      </div>
      {isForbidden(error) ? (
        <p className="muted" role="status">{LINES_READ_FORBIDDEN}</p>
      ) : (
        <ErrorBanner error={error} onDismiss={() => setError(null)} />
      )}
      {result && (
        <>
          <p role="status" data-testid="compare-count">
            {result.diff_count === 0
              ? 'No differences.'
              : `${result.diff_count} of ${result.left_line_count} lines differ.`}
          </p>
          {result.diffs.length > 0 && (
            <ul className="review-diffs" data-testid="compare-list">
              {result.diffs.map((d) => (
                <li key={d.idx}>
                  <span className="muted">#{lineNumber(d.idx)}</span> <span lang={textLang}>{d.zh}</span>
                  <div className="review-diff-pair">
                    <del>
                      <span className="sr-only">Older: </span>
                      {d.left_en || '(blank)'}
                    </del>
                    <ins>
                      <span className="sr-only">Newer: </span>
                      {d.right_en || '(blank)'}
                    </ins>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </>
  )
}
