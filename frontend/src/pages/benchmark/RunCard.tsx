import { useContext, useEffect, useMemo, useRef, useState } from 'react'

import { FlatPaneContext } from '../../components/flatPane'
import { estimateBenchmark, startBenchmarkRun } from '../../api/benchmark'
import type { BenchmarkConfig, BenchmarkEstimate, BenchmarkOptions, BenchmarkRunStarted, BenchmarkSet, BenchmarkStage, BenchmarkTier } from '../../types/benchmark'
import { modelOptionLabel } from '../../api/translate'
import { Field } from '../../components/Field'
import { Section } from '../../components/Section'
import { Toggle } from '../../components/Toggle'
import { buttonClass } from '../../components/uiClasses'
import { PRICE_NOT_KNOWN } from '../../helpText'
import { TranscribeOptionsFields } from './TranscribeOptionsFields'
import { TranslateOptionsFields } from './TranslateOptionsFields'
import { usePersistedState } from '../../hooks/usePersistedState'
import { useReadiness } from '../../hooks/useReadiness'
import { NeedsInstall } from '../readiness/NeedsInstall'
import { ocrBackendNeed } from '../readiness/needs'
import type { JobRecord } from '../../types/jobs'
import { engineOptionLabel } from '../translatePage'
import { EngineBlockNotes } from './EngineBlockNotes'
import { BenchSection } from './BenchSection'
import { NO_CASES_HINT } from './benchmarkHelp'
import {
  JUDGE_SAME_MODEL_WARNING, OCR_LABELS, STAGE_LABELS, TIER_LABELS, casesInSelection, comparePrefill, configLabel, defaultConfig,
  enginesMissingKey, estimateKey, formatCost, judgeOverlap, parseCompareParam, plainError, restoreConfigs, runRequestBody,
  selectionProblems, setOptions, startState, whisperChoiceGroups, type ComparePrefill, type JudgePick, type RunSelection,
} from './benchmarkForm'

type Props = {
  options: BenchmarkOptions
  sets: BenchmarkSet[]
  pcRemote: boolean
  job: JobRecord | null
  running: boolean
  onStarted: (res: BenchmarkRunStarted) => void
  onStop: () => void
  // The raw ?compare= value of a "Compare in Benchmark Lab" link (Model health).
  compare?: string
}

const STAGES: BenchmarkStage[] = ['translation', 'transcription', 'ocr']

const ESTIMATE_DELAY_MS = 600

/** "Run a benchmark": what to run, on which cases; the estimate appears by itself, then Start. */
export function RunCard({ options, sets, pcRemote, job, running, onStarted, onStop, compare }: Props) {
  const [stage, setStage] = usePersistedState<string>('benchmark.stage', 'translation')
  const st: BenchmarkStage = STAGES.includes(stage as BenchmarkStage) ? (stage as BenchmarkStage) : 'translation'
  const [tier, setTier] = usePersistedState<string>('benchmark.tier', '')
  const [setName, setSetName] = usePersistedState<string>('benchmark.set', '')
  const [promptVersion, setPromptVersion] = usePersistedState<string>('benchmark.promptVersion', '')
  const [savedConfigs, setSavedConfigs] = usePersistedState<Record<string, unknown>>('benchmark.configs', {})
  const [label, setLabel] = useState('')
  const [savedJudge, setSavedJudge] = usePersistedState<JudgePick | null>('benchmark.judge', null)
  const [allowSameJudge, setAllowSameJudge] = useState(false)
  const [estimate, setEstimate] = useState<BenchmarkEstimate | null>(null)
  const [estimateFor, setEstimateFor] = useState<string | null>(null)
  const [busy, setBusy] = useState<'estimate' | 'start' | null>(null)
  // An error belongs to the selection it was about (keyed like the estimate).
  const [failure, setFailure] = useState<{ key: string; text: string } | null>(null)

  const configs = useMemo(() => restoreConfigs(st, savedConfigs[st], options), [st, savedConfigs, options])
  const setConfigs = (next: BenchmarkConfig[]) => setSavedConfigs({ ...savedConfigs, [st]: next })

  // A compare link sets up a translation run of those engines once (and is
  // remembered like any other pick); the query then leaves the address bar
  // so a reload doesn't undo later changes.
  const [prefill, setPrefill] = useState<ComparePrefill | null>(null)
  const appliedCompare = useRef<string | null>(null)
  useEffect(() => {
    if (!compare || appliedCompare.current === compare) return
    appliedCompare.current = compare
    const p = comparePrefill(parseCompareParam(compare), options)
    if (p.configs.length) {
      setStage('translation')
      setSavedConfigs({ ...savedConfigs, translation: p.configs })
    }
    setPrefill(p)
    if (window.location.hash.startsWith('#/benchmark?')) window.history.replaceState(window.history.state, '', '#/benchmark')
  }, [compare, options, savedConfigs, setStage, setSavedConfigs])

  const tierValue = (options.tiers as string[]).includes(tier) ? (tier as BenchmarkTier) : ''
  const setChoices = setOptions(sets, st, tierValue)
  const setValue = setChoices.includes(setName) ? setName : ''
  // A remembered judge only counts while its engine is still offered, and only for translation; a model
  // that is no longer offered falls back to the engine's default.
  const judgeEngine = st === 'translation' ? options.translation_engines.find((e) => e.name === savedJudge?.engine) : undefined
  const judge = savedJudge && judgeEngine
    ? { ...savedJudge, model: judgeEngine.models?.includes(savedJudge.model) ? savedJudge.model : '' }
    : null
  // What the closed fold still says: the judge, the label and the tag, so a set choice is never hidden.
  const moreSummary = [
    st === 'translation' ? (judge ? `judge ${configLabel(st, judge.engine, judge.model)}` : 'no judge') : null,
    label.trim() ? `label “${label.trim()}”` : 'no label',
    promptVersion.trim() ? `prompt ${promptVersion.trim()}` : null,
  ].filter(Boolean).join(' · ')
  const sel: RunSelection = { stage: st, configs, tier: tierValue, setName: setValue, label, promptVersion, judge, allowSameJudge }
  const overlap = judgeOverlap(sel)
  const caseCount = casesInSelection(sets, st, tierValue, setValue)
  const key = estimateKey(sel, caseCount)
  const shown = estimate && estimateFor === key ? estimate : null
  const missingKeys = enginesMissingKey(sel, options.translation_engines)
  const problems = selectionProblems(sel, options.max_configs)
  const start = startState({ sel, maxConfigs: options.max_configs, estimate, estimateFor, caseCount, pcRemote, running, missingKeys })

  const error = failure && failure.key === key ? failure.text : null
  const setError = (text: string | null) => setFailure(text ? { key, text } : null)

  // The card stays mounted under its hidden tab; estimating there would spend a call nobody looks at.
  const onScreen = useContext(FlatPaneContext)?.showing ?? true
  const needsEstimate = onScreen && problems.length === 0 && !shown && !error && !running
  // Waits for the choices to stop changing so typing in a field doesn't send one estimate per key.
  useEffect(() => {
    if (!needsEstimate) return
    let cancelled = false
    const timer = window.setTimeout(async () => {
      setBusy('estimate')
      try {
        const est = await estimateBenchmark(runRequestBody(sel))
        if (cancelled) return
        setEstimate(est)
        setEstimateFor(key)
      } catch (e) {
        if (!cancelled) setFailure({ key, text: plainError(e) })
      } finally {
        if (!cancelled) setBusy(null)
      }
    }, ESTIMATE_DELAY_MS)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
      setBusy((b) => (b === 'estimate' ? null : b))
    }
    // The key stands for the whole selection; listing sel would restart the timer on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [needsEstimate, key])

  const runStart = async () => {
    setBusy('start')
    setError(null)
    try {
      const res = await startBenchmarkRun(runRequestBody(sel))
      setEstimate(null)
      setEstimateFor(null)
      onStarted(res)
    } catch (e) {
      setError(plainError(e, { pcOnly: true }))
    } finally {
      setBusy(null)
    }
  }

  const updateConfig = (i: number, next: BenchmarkConfig) => setConfigs(configs.map((c, j) => (j === i ? next : c)))
  const addConfig = () => {
    const d = defaultConfig(st, options, configs)
    if (d) setConfigs([...configs, d])
  }
  const canAdd = configs.length < options.max_configs && defaultConfig(st, options, configs) !== null
  const arena = configs.length >= 2
  const startLabel = arena ? `Start arena (${configs.length} engines)` : 'Start run'
  const reasonId = 'bench-start-reason'

  return (
    <BenchSection
      id="run"
      meta={`${caseCount} ${caseCount === 1 ? 'case' : 'cases'} selected${arena ? ' · Model Arena' : ''}`}
      className="bench-run"
    >
      <div className="field-row">
        <Field label="Stage" help="What is being tested: a translation engine, a Whisper model or an OCR backend.">
          <select value={st} onChange={(e) => setStage(e.target.value)}>
            {STAGES.map((s) => (
              <option key={s} value={s}>{STAGE_LABELS[s]}</option>
            ))}
          </select>
        </Field>
        <Field label="Tier">
          <select value={tierValue} onChange={(e) => setTier(e.target.value)}>
            <option value="">Any tier</option>
            {options.tiers.map((t) => (
              <option key={t} value={t}>{TIER_LABELS[t] ?? t}</option>
            ))}
          </select>
        </Field>
        <Field label="Golden set">
          <select value={setValue} onChange={(e) => setSetName(e.target.value)}>
            <option value="">Any set</option>
            {setChoices.map((s) => (
              <option key={s} value={s}>{s}</option>
            ))}
          </select>
        </Field>
      </div>
      {st === 'translation' && caseCount === 0 && <p className="muted" data-testid="bench-no-cases">{NO_CASES_HINT}</p>}
      {st !== 'translation' && caseCount === 0 && (
        <p className="muted">
          {st === 'transcription' ? 'Transcription' : 'OCR'} cases are audio or image files registered on the PC; this page
          can only add translation cases.
        </p>
      )}

      {prefill && <PrefillNote prefill={prefill} onDismiss={() => setPrefill(null)} />}

      <fieldset className="bench-configs">
        <legend>Engines to compare</legend>
        <ol className="bench-config-list">
          {configs.map((c, i) => (
            <li key={i}>
              <ConfigRow stage={st} options={options} config={c} index={i} onChange={(next) => updateConfig(i, next)} />
              {configs.length > 1 && (
                <button
                  type="button"
                  className={buttonClass('ghost', 'sm')}
                  aria-label={`Remove ${configLabel(st, c.engine, c.model)}`}
                  onClick={() => setConfigs(configs.filter((_, j) => j !== i))}
                >
                  Remove
                </button>
              )}
            </li>
          ))}
        </ol>
        <div className="actions">
          {canAdd && (
            <button type="button" className={buttonClass('ghost', 'sm')} onClick={addConfig}>
              Add engine
            </button>
          )}
          <span className="muted">
            {arena
              ? 'Model Arena: the same cases go through each engine in turn, then compare them side by side.'
              : `Add up to ${options.max_configs} engines to compare them in a Model Arena.`}
          </span>
        </div>
      </fieldset>

      <Section title="More options" summary={moreSummary} storageKey="benchmark.runMore" keepFold>
        {st === 'translation' && (
          <JudgeFields
            options={options}
            judge={judge}
            overlapCount={overlap.length}
            allowSame={allowSameJudge}
            onJudge={(next) => {
              setSavedJudge(next)
              setAllowSameJudge(false)
            }}
            onAllowSame={setAllowSameJudge}
          />
        )}

        <div className="field-row">
          <Field label="Run label" help="A name for this run in the list, e.g. “new glossary”.">
            <input value={label} maxLength={120} onChange={(e) => setLabel(e.target.value)} placeholder="Optional" />
          </Field>
          <Field label="Prompt version" help="Your own tag for the prompt or settings being tested, so a change can be proven better or worse. Remembered.">
            <input value={promptVersion} maxLength={60} onChange={(e) => setPromptVersion(e.target.value)} placeholder="e.g. v2" />
          </Field>
        </div>
      </Section>

      <EngineBlockNotes engines={missingKeys} />

      {/* The region stays mounted so a screen reader announces the result when it arrives. */}
      <div role="status">{shown && <EstimateBlock est={shown} stage={st} />}</div>

      <div className="actions bench-run-actions">
        <button
          type="button"
          className={buttonClass('primary')}
          disabled={!start.ok || busy !== null}
          aria-describedby={start.ok ? undefined : reasonId}
          onClick={() => void runStart()}
        >
          {busy === 'start' ? 'Starting…' : startLabel}
        </button>
      </div>
      {!start.ok && !running && (
        <p id={reasonId} className="muted" data-testid="start-reason">
          {start.reasons[0]}
        </p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {running && <JobProgress job={job} onStop={onStop} />}
    </BenchSection>
  )
}

function ConfigRow({ stage, options, config, index, onChange }: {
  stage: BenchmarkStage
  options: BenchmarkOptions
  config: BenchmarkConfig
  index: number
  onChange: (next: BenchmarkConfig) => void
}) {
  const n = index + 1
  const { readiness } = useReadiness()
  const ocrNeed = stage === 'ocr' ? ocrBackendNeed(readiness, config.engine) : null
  if (stage === 'transcription') {
    const whisperGroups = whisperChoiceGroups(options)
    const limitedPick = whisperGroups.limited.find((m) => m.size === config.model)
    const recogniser = options.transcription_backends.find((b) => b.name === config.engine)
    const help = recogniser
      ? [recogniser.problem, `${recogniser.label} runs only when it is installed and its model is already downloaded; the Lab does not download it.`, config.engine === 'anime_whisper' ? 'Japanese only.' : null].filter(Boolean).join(' ')
      : limitedPick ? `${limitedPick.reasons.join(' ')} The run is refused on a case in a language this does not fit.` : undefined
    // Switching recogniser keeps the options typed so far: comparing two models at the same settings is the common case.
    const pick = (value: string) => {
      const keep = config.options ? { options: config.options } : {}
      onChange(options.transcription_backends.some((b) => b.name === value) ? { engine: value, ...keep } : { engine: 'whisper', model: value, ...keep })
    }
    return (
      <div className="bench-transcribe-config">
        <Field label={`Speech recogniser ${n}`} help={help}>
          <select value={recogniser ? config.engine : config.model ?? ''} onChange={(e) => pick(e.target.value)}>
            {whisperGroups.everywhere.map((s) => (
              <option key={s} value={s}>{s}</option>
            ))}
            {whisperGroups.limited.length > 0 && (
              <optgroup label="Not recommended for every language">
                {whisperGroups.limited.map((m) => (
                  <option key={m.size} value={m.size} title={m.reasons.join(' ')}>{m.size}</option>
                ))}
              </optgroup>
            )}
            {options.transcription_backends.length > 0 && (
              <optgroup label="Other recognisers (must be installed)">
                {options.transcription_backends.map((b) => (
                  <option key={b.name} value={b.name} disabled={!!b.problem && b.name !== config.engine} title={b.problem ?? undefined}>
                    {b.problem ? `${b.label} (not ready)` : b.label}
                  </option>
                ))}
              </optgroup>
            )}
          </select>
        </Field>
        <TranscribeOptionsFields options={options} config={config} onChange={onChange} />
      </div>
    )
  }
  if (stage === 'ocr') {
    const visionEngines = options.translation_engines.filter((e) => options.vision_engines.includes(e.name))
    const vision = visionEngines.find((e) => e.name === config.engine)
    return (
      <div className="bench-config-fields">
        <Field label={`OCR backend ${n}`}>
          <select value={config.engine} onChange={(e) => onChange({ engine: e.target.value })}>
            {options.ocr_backends.map((b) => (
              <option key={b} value={b}>{OCR_LABELS[b] ?? b}{ocrBackendNeed(readiness, b) ? ' (not installed)' : ''}</option>
            ))}
            {visionEngines.length > 0 && (
              <optgroup label="Vision models">
                {visionEngines.map((e) => (
                  <option key={e.name} value={e.name}>{engineOptionLabel(e)}</option>
                ))}
              </optgroup>
            )}
          </select>
        </Field>
        {vision?.models && (
          <Field label={`Model ${n}`}>
            <select
              value={config.model ?? ''}
              onChange={(e) => onChange(e.target.value ? { engine: config.engine, model: e.target.value } : { engine: config.engine })}
            >
              <option value="">Default</option>
              {vision.models.map((m) => (
                <option key={m} value={m}>{modelOptionLabel(vision, m)}</option>
              ))}
            </select>
          </Field>
        )}
        {ocrNeed && <NeedsInstall need={ocrNeed} />}
      </div>
    )
  }
  const engine = options.translation_engines.find((e) => e.name === config.engine)
  // A change of engine or model keeps how the arm is run; only the options typed so far are kept, so
  // comparing two engines at the same settings is the common case.
  const keep = config.translate ? { translate: config.translate } : {}
  return (
    <div className="bench-translate-config">
    <div className="bench-config-fields">
      <Field label={`Engine ${n}`}>
        <select value={config.engine} onChange={(e) => onChange({ engine: e.target.value, ...keep })}>
          {options.translation_engines.map((e) => (
            <option key={e.name} value={e.name}>{engineOptionLabel(e)}</option>
          ))}
        </select>
      </Field>
      {engine?.models && (
        <Field label={`Model ${n}`}>
          <select
            value={config.model ?? ''}
            onChange={(e) => onChange(e.target.value ? { engine: config.engine, model: e.target.value, ...keep } : { engine: config.engine, ...keep })}
          >
            <option value="">Default</option>
            {engine.models.map((m) => (
              <option key={m} value={m}>{modelOptionLabel(engine, m)}</option>
            ))}
          </select>
        </Field>
      )}
    </div>
    <TranslateOptionsFields options={options} config={config} onChange={onChange} />
    </div>
  )
}

function JudgeFields({ options, judge, overlapCount, allowSame, onJudge, onAllowSame }: {
  options: BenchmarkOptions
  judge: JudgePick | null
  overlapCount: number
  allowSame: boolean
  onJudge: (next: JudgePick | null) => void
  onAllowSame: (on: boolean) => void
}) {
  const engine = judge ? options.translation_engines.find((e) => e.name === judge.engine) : undefined
  return (
    <fieldset className="bench-judge">
      <legend>Judge (optional)</legend>
      <div className="bench-config-fields">
        <Field
          label="Judge engine"
          help="Also have a model score each output for accuracy, tone and naturalness, without knowing which engine wrote it. The similarity score stays the main number."
        >
          <select value={judge?.engine ?? ''} onChange={(e) => onJudge(e.target.value ? { engine: e.target.value, model: '' } : null)}>
            <option value="">No judge</option>
            {options.translation_engines.map((e) => (
              <option key={e.name} value={e.name}>{engineOptionLabel(e)}</option>
            ))}
          </select>
        </Field>
        {judge && engine?.models && (
          <Field label="Judge model">
            <select value={judge.model} onChange={(e) => onJudge({ engine: judge.engine, model: e.target.value })}>
              <option value="">Default</option>
              {engine.models.map((m) => (
                <option key={m} value={m}>{modelOptionLabel(engine, m)}</option>
              ))}
            </select>
          </Field>
        )}
      </div>
      {judge && (
        <p className="muted">One extra call per case. Its cost is estimated below and counts toward the monthly cap.</p>
      )}
      {overlapCount > 0 && (
        <div className="warn bench-judge-warning" role="alert" data-testid="judge-same-warning">
          <p>{JUDGE_SAME_MODEL_WARNING}</p>
          <Field label="Judge with it anyway">
            <Toggle checked={allowSame} onChange={onAllowSame} />
          </Field>
        </div>
      )}
    </fieldset>
  )
}

function PrefillNote({ prefill, onDismiss }: { prefill: ComparePrefill; onDismiss: () => void }) {
  const names = prefill.configs.map((c) => configLabel('translation', c.engine, c.model))
  return (
    <div className="bench-prefill" role="status" data-testid="bench-compare-note">
      <p>
        {names.length >= 2
          ? `Set up from Cloud models: ${names.join(' vs ')}. Pick a golden set, then estimate the cost.`
          : names.length === 1
            ? `Set up from Cloud models: ${names[0]}. Add another engine to compare, or estimate the cost.`
            : 'Nothing from that Cloud models link can be run here; your engine picks are unchanged.'}
      </p>
      {prefill.notes.length > 0 && (
        <ul>
          {prefill.notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      )}
      <button type="button" className={buttonClass('ghost', 'sm')} onClick={onDismiss}>
        Dismiss
      </button>
    </div>
  )
}

export function EstimateBlock({ est, stage }: { est: BenchmarkEstimate; stage: BenchmarkStage }) {
  const capLine = est.monthly_cap_usd > 0
    ? `This month: ${formatCost(est.month_spend_usd)} spent of a ${formatCost(est.monthly_cap_usd)} cap${
        est.remaining_usd != null ? ` · ${formatCost(est.remaining_usd)} left` : ''}`
    : `This month: ${formatCost(est.month_spend_usd)} spent · no monthly cap set`
  const warning = est.monthly_refusal ?? (est.estimate_above_cap
    ? `This run is estimated at ${formatCost(est.estimated_cost_usd)}, more than what's left of this month's cap.`
    : null)
  return (
    <div className="bench-estimate" data-testid="bench-estimate">
      <p>
        <strong>Estimate for {est.case_count} {est.case_count === 1 ? 'case' : 'cases'}:</strong>{' '}
        <span className="num">{!est.price_unknown ? formatCost(est.estimated_cost_usd)
          : est.estimated_cost_usd > 0 ? `${formatCost(est.estimated_cost_usd)}, plus an engine whose price isn't known` : PRICE_NOT_KNOWN}</span>
        {stage !== 'translation' && est.estimated_cost_usd === 0 && !est.price_unknown && <span className="muted"> (runs on this PC; nothing is spent)</span>}
      </p>
      <ul className="bench-estimate-list">
        {est.configs.map((c, i) => (
          <li key={i}>
            <span>{configLabel(stage, c.engine, c.model)}</span>
            <span className="num">{c.price_unknown ? PRICE_NOT_KNOWN : formatCost(c.estimated_cost_usd)}</span>
          </li>
        ))}
        {est.judge && (
          <li data-testid="estimate-judge">
            <span>Judge: {configLabel(stage, est.judge.engine, est.judge.model)}</span>
            <span className="num">{est.judge.price_unknown ? PRICE_NOT_KNOWN : formatCost(est.judge.estimated_cost_usd)}</span>
          </li>
        )}
      </ul>
      {est.judge?.warning && (
        <p className="warn" role="note">
          {est.judge.warning}
        </p>
      )}
      <p className="muted num">{capLine}</p>
      {warning && (
        <p className="warn" role="alert">
          {warning}
        </p>
      )}
    </div>
  )
}

export function JobProgress({ job, onStop }: { job: JobRecord | null; onStop: () => void }) {
  const pct = job?.progress != null ? Math.round(job.progress * 100) : null
  return (
    <div className="bench-progress" data-testid="bench-progress" role="status">
      <div className="bench-progress-line">
        <span>
          Running{pct != null ? ` · ${pct}%` : '…'}
          {job?.message ? <span className="muted"> · {job.message}</span> : null}
        </span>
        <button type="button" className={buttonClass('ghost', 'sm')} onClick={onStop}>
          Stop
        </button>
      </div>
      <progress max={100} value={pct ?? undefined} aria-label="Benchmark progress" />
    </div>
  )
}
