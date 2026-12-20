import { useEffect, useRef, useState } from 'react'

import { arenaExportUrl, getBenchmarkArena, getBenchmarkRun, runExportUrl } from '../../api/benchmark'
import type { BenchmarkArena, BenchmarkResult, BenchmarkRun } from '../../types/benchmark'
import { Badge } from '../../components/Badge'
import { Card } from '../../components/Card'
import { buttonClass } from '../../components/uiClasses'
import { BlindPick } from './BlindPick'
import { pickTotalsLine } from './blindPickText'
import {
  arenaRunNames, deltaTone, leftOutLine, formatCost, formatDelta, formatJudgeScore, formatLatency, formatScore, judgeRunLine, metricName, metricNote,
  mixedMetricNote, mixedScorerNote, plainError, timingLine, caseTimingLine, runTextChecksLine, resultTextChecksLine,
  runConfigLabel, runExtraLabel, runStatusLabel, scriptCountsLine, runStatusTone, benchmarkTierLabel, tierTone,
} from './benchmarkForm'

/** What to show: 2-4 runs side by side, or one run's own results. */
export type ArenaTarget = { kind: 'arena'; runIds: number[] } | { kind: 'run'; runId: number }

const exportUrl = (target: ArenaTarget, format: 'csv' | 'json') =>
  target.kind === 'arena' ? arenaExportUrl(target.runIds, format) : runExportUrl(target.runId, format)

/** A single run's results in the Arena's shape (no source/reference: GET /runs/{id} doesn't carry them). */
function singleRunArena(run: BenchmarkRun, results: BenchmarkResult[]): BenchmarkArena {
  return {
    runs: [run],
    rows: results.map((r) => ({ case_id: r.case_id, label: r.case_label, source_text: null, reference_text: null, tier: null, ref_version: 1, results: [r] })),
  }
}

export function ArenaView({ target, phone, onClose }: { target: ArenaTarget; phone: boolean; onClose: () => void }) {
  const [data, setData] = useState<{ key: string; arena: BenchmarkArena } | null>(null)
  const [failure, setFailure] = useState<{ key: string; text: string } | null>(null)
  const [reloads, setReloads] = useState(0)
  const ref = useRef<HTMLDivElement>(null)
  const key = target.kind === 'arena' ? `a:${target.runIds.join(',')}` : `r:${target.runId}`

  useEffect(() => {
    let live = true
    const load = target.kind === 'arena'
      ? getBenchmarkArena(target.runIds)
      : getBenchmarkRun(target.runId).then((d) => singleRunArena(d.run, d.results))
    load.then(
      (arena) => live && setData({ key, arena }),
      (e: unknown) => live && setFailure({ key, text: plainError(e) }),
    )
    return () => {
      live = false
    }
  }, [target, key, reloads])

  useEffect(() => {
    ref.current?.scrollIntoView?.({ block: 'start' })
  }, [key])

  const arena = data?.key === key ? data.arena : null
  const error = failure?.key === key ? failure.text : null
  const many = target.kind === 'arena'
  const title = many ? 'Model Arena' : 'Run results'
  const stage = arena?.runs[0]?.stage ?? null
  const names = arena ? arenaRunNames(arena.runs) : []

  return (
    <div ref={ref} className="bench-arena-anchor">
      <Card
        title={title}
        meta={arena ? `${arena.rows.length} ${arena.rows.length === 1 ? 'case' : 'cases'}${many ? ` · ${arena.runs.length} runs` : ''}` : undefined}
        actions={
          <>
            {arena && (
              <span className="bench-export" role="group" aria-label="Export">
                <a className={buttonClass('ghost', 'sm')} href={exportUrl(target, 'csv')} download>Export CSV</a>
                <a className={buttonClass('ghost', 'sm')} href={exportUrl(target, 'json')} download>Export JSON</a>
              </span>
            )}
            <button type="button" className={buttonClass('ghost', 'sm')} onClick={onClose}>
              Close
            </button>
          </>
        }
        className="bench-arena"
        aria-label={title}
      >
        {!arena && !error && <p className="muted">Loading…</p>}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {arena && (
          <>
            <p className="muted">{metricNote(stage)}</p>
            {many && (
              <p className={arena.left_out?.total ? 'warn' : 'muted'} role="note" data-testid="arena-left-out">
                {leftOutLine(arena.rows.length, arena.left_out)}
              </p>
            )}
            {(mixedScorerNote(arena.rows) || mixedMetricNote(arena.rows)) && (
              <p className="warn" role="note" data-testid="bench-mixed-scorers">
                {mixedScorerNote(arena.rows) || mixedMetricNote(arena.rows)}
              </p>
            )}
            <ol className="bench-arena-runs" data-cols={phone ? 1 : arena.runs.length} aria-label="Runs compared">
              {arena.runs.map((r, i) => (
                <li key={r.id} className="bench-arena-run">
                  <strong>{runConfigLabel(r)}</strong>
                  <span className="muted">
                    {runExtraLabel(r) || `Run ${r.id}`}
                    {r.prompt_version ? ` · prompt ${r.prompt_version}` : ''}
                  </span>
                  <span className="bench-score num">{formatScore(r.aggregate_score)}</span>
                  <span className="pill-row">
                    {many && i > 0 && <Badge tone={deltaTone(r.delta_vs_first)}>{formatDelta(r.delta_vs_first)} vs first</Badge>}
                    {many && i === 0 && <Badge tone="neutral">Baseline</Badge>}
                    <Badge tone={runStatusTone(r.status)}>{runStatusLabel(r.status)}</Badge>
                  </span>
                  <span className="muted num">
                    {r.passed_count}/{r.scored_count} passed · {formatLatency(r.avg_latency_seconds)} avg · {formatCost(r.total_cost_usd)}
                    {r.error_count ? ` · ${r.error_count} errors` : ''}
                  </span>
                  {r.script_counts && (
                    <span className="muted num" data-testid="arena-script-counts">
                      {scriptCountsLine(r.script_counts)}
                    </span>
                  )}
                  {runTextChecksLine(r.gender_flips, r.names_missed_count) && (
                    <span className="muted num" data-testid="arena-text-checks">
                      {runTextChecksLine(r.gender_flips, r.names_missed_count)}
                    </span>
                  )}
                  {timingLine(r.timing) && (
                    <span className="muted num" data-testid="arena-timing">
                      {timingLine(r.timing)}
                    </span>
                  )}
                  {r.timing_verdict && r.timing_verdict.state !== 'untimed' && (
                    <span className={r.timing_verdict.state === 'cer_worse' ? 'warn' : 'muted'} data-testid="arena-timing-verdict">
                      {r.timing_verdict.text}
                    </span>
                  )}
                  {r.judge && (
                    <span className="muted num" data-testid="arena-judge">
                      {judgeRunLine(r.judge)}
                    </span>
                  )}
                  {r.picks && (
                    <span className="muted num" data-testid="arena-picks">
                      {pickTotalsLine(r.picks)}
                    </span>
                  )}
                  {r.judge?.same_as_tested && <span className="warn">Judged by a model that was also tested; its scores here are biased.</span>}
                  {r.note && <span className="muted">{r.note}</span>}
                </li>
              ))}
            </ol>
            {many && arena.runs.length === 2 && arena.runs[0].stage !== 'ocr' && (
              <BlindPick runA={arena.runs[0].id} runB={arena.runs[1].id} onSaved={() => setReloads((n) => n + 1)} />
            )}
            {arena.rows.length === 0 ? (
              <p className="muted">No results recorded yet.</p>
            ) : (
              <ol className="bench-arena-rows" aria-label="Cases">
                {arena.rows.map((row, idx) => (
                  <li key={row.case_id ?? `i${idx}`} className="bench-arena-row">
                    <div className="bench-arena-case">
                      <strong>{row.label || `Case ${row.case_id ?? idx + 1}`}</strong>
                      {row.tier && <Badge tone={tierTone(row.tier)}>{benchmarkTierLabel(row.tier)}</Badge>}
                    </div>
                    {(row.source_text || row.reference_text) && (
                      <dl className="bench-arena-texts">
                        {row.source_text && (
                          <div>
                            <dt>Source</dt>
                            <dd>{row.source_text}</dd>
                          </div>
                        )}
                        <div>
                          <dt>Reference</dt>
                          <dd>{row.reference_text || <span className="muted">None (not scored)</span>}</dd>
                        </div>
                      </dl>
                    )}
                    <div className="bench-arena-cells" data-cols={phone ? 1 : arena.runs.length}>
                      {row.results.map((res, i) => (
                        <ResultCell key={i} res={res} name={names[i] ?? ''} showRun={many} />
                      ))}
                    </div>
                  </li>
                ))}
              </ol>
            )}
          </>
        )}
      </Card>
    </div>
  )
}

function ResultCell({ res, name, showRun }: { res: BenchmarkResult | null; name: string; showRun: boolean }) {
  return (
    <div className="bench-arena-cell" aria-label={showRun ? `Output of ${name}` : 'Output'}>
      {showRun && <span className="bench-cell-run muted">{name}</span>}
      {!res ? (
        <p className="muted">Not run on this case.</p>
      ) : (
        <>
          {res.error ? <p className="error">{res.error}</p> : <p className="bench-output">{res.output_text || <span className="muted">(empty)</span>}</p>}
          <span className="pill-row">
            {res.passed === true && <Badge tone="ok">Pass</Badge>}
            {res.passed === false && <Badge tone="bad">Fail</Badge>}
            {res.passed == null && <Badge tone="neutral">Not scored</Badge>}
            {res.score != null && (
              <span className="muted num">
                {formatScore(res.score)} {metricName(res.metric)}
                {res.scorer === 'jiwer' ? ' (jiwer)' : ''}
              </span>
            )}
            {res.duration_seconds != null && <span className="muted num">{formatLatency(res.duration_seconds)}</span>}
          </span>
          {res.script_counts && (
            <span className="muted num" data-testid="result-script-counts">
              {scriptCountsLine(res.script_counts)}
            </span>
          )}
          {resultTextChecksLine(res.gender_flip, res.names_missed) && (
            <span className="warn num" data-testid="result-text-checks">
              {resultTextChecksLine(res.gender_flip, res.names_missed)}
            </span>
          )}
          {res.timing && <span className="muted num" data-testid="result-timing">{caseTimingLine(res.timing)}</span>}
          {res.judge && <span className="muted num" data-testid="result-judge">Judge {formatJudgeScore(res.judge)}</span>}
          {res.picks && <span className="muted num" data-testid="result-picks">{pickTotalsLine(res.picks)}</span>}
        </>
      )}
    </div>
  )
}
