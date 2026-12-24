// Pure form logic for the Translate stage (no React), so it can be unit
// tested. Ranges mirror api/schemas/translate.py TranslateRunStart.

import { formatRange } from './formatRange'
import type { ProfileOptions } from '../../types/library'
import type {
  EstimateParams,
  FallbackEngine,
  TranslatePresetApplied,
  TranslatePresetBody,
  TranslateRunConfig,
  TranslateRunEstimate,
  TranslateRunStartBody,
  WorkflowTierApplied,
} from '../../types/translateStage'

export const MAX_FALLBACKS = 2

// Limits of the numeric fields; the field hints and the validation messages read them from here.
const BATCH_SIZE_MIN = 1
const BATCH_SIZE_MAX = 90
const CONTEXT_MIN = 0
const CONTEXT_MAX = 100
export const batchSizeRange = () => formatRange(BATCH_SIZE_MIN, BATCH_SIZE_MAX, 'lines')
export const contextRange = () => formatRange(CONTEXT_MIN, CONTEXT_MAX, 'lines')

// Bump when the remembered form changes meaning. Drafts written before the
// version existed (or with an older one) may hold a batch size that was
// the engine default at the time but is not any more.
const RUN_OPTIONS_VERSION = 2
// Batch sizes that were an engine's default before Sonnet's became 60.
const SUPERSEDED_BATCH_DEFAULTS = ['30']

export interface RunForm {
  engine: string // '' = the drama's configured default engine
  model: string // '' = engine default
  style_preset: string
  style_note: string
  locale: string
  batch_size: string
  context_window: string
  context_window_ahead: string
  cost_cap: string // '' = no per-job cap
  fallbacks: string[] // engine names, in order
  force: boolean
  forceConfirmed: boolean
  reflect: boolean
  bulk: boolean
  female_pronouns: boolean // she/her default for ambiguous pronouns
  genre_notes: boolean // baihe/GL genre guidance in the prompt
  memory_examples: boolean // this run only: approved translation-memory pairs of the series as prompt examples
  chapter_from: string // a novel's chapters for this run only; '' = from the first
  chapter_to: string // '' = to the last
}

// Engines that only translate (no free-form prompting) cannot run Reflect.
// Mirrors engine_backends.engine_registry.TRANSLATION_ONLY_ENGINES.
// Mutable only so tests can register a stand-in; the app never changes it.
export const TRANSLATION_ONLY: string[] = []

export function isTranslationOnly(engine: string): boolean {
  return TRANSLATION_ONLY.includes(engine)
}

export function reflectAvailable(engine: string): boolean {
  return !isTranslationOnly(engine)
}

// A fallback chain can't mix AI (instruction-following) engines with
// translation-only ones (services/translate_run_service.py refuses it).
export function sameEngineKind(a: string, b: string): boolean {
  return isTranslationOnly(a) === isTranslationOnly(b)
}

export const FALLBACK_KIND_MESSAGE =
  'Fallback engines must be the same kind as the main engine: AI engines with AI engines, translation-only with translation-only.'

// The engines fallback slot `slot` may offer: the same kind as the main
// engine, not the main engine itself, and not one chosen in another slot.
export function fallbackOptions(engines: string[], primary: string, fallbacks: string[], slot: number): string[] {
  const taken = new Set(fallbacks.filter((e, i) => i !== slot && e))
  return engines.filter((e) => e !== primary && !taken.has(e) && sameEngineKind(e, primary))
}

// True when a chosen fallback is a different kind from the main engine
// (e.g. the main engine was switched after the fallbacks were picked).
export function fallbackKindMismatch(primary: string, fallbacks: string[]): boolean {
  return fallbacks.some((e) => e && !sameEngineKind(e, primary))
}

export function bulkAvailable(engine: string, supported: string[]): boolean {
  return supported.includes(engine)
}

// Bulk Reflect needs a batch API (Claude or Gemini), not DeepSeek off-peak.
export function bulkReflectAvailable(engine: string, supported: string[]): boolean {
  return bulkAvailable(engine, supported) && engine !== 'deepseek'
}

// A drama's preset values (POST /api/dramas preset_defaults) that the
// Translate form starts from. engine_model belongs to the drama's saved
// engine (the preset's), so it only applies while that engine is used.
interface PresetStart {
  style_preset?: string
  locale?: string
  default_female_pronouns?: boolean
  include_genre_notes?: boolean
  engine_model?: string
}

const presetKey = (dramaId: number) => `baihe.translatePreset.${dramaId}`

// Titles created before profiles were saved on the title kept the preset's
// style, locale and toggles here, in this browser only. Nothing writes it any
// more (a profile's values now live on the title); the Translate stage still
// reads it for those older titles.
export function loadPresetStart(dramaId: number): PresetStart {
  try {
    const raw = localStorage.getItem(presetKey(dramaId))
    const v: unknown = raw ? JSON.parse(raw) : null
    if (!v || typeof v !== 'object') return {}
    const o = v as Record<string, unknown>
    const out: PresetStart = {}
    if (typeof o.style_preset === 'string') out.style_preset = o.style_preset
    if (typeof o.locale === 'string') out.locale = o.locale
    if (typeof o.default_female_pronouns === 'boolean') out.default_female_pronouns = o.default_female_pronouns
    if (typeof o.include_genre_notes === 'boolean') out.include_genre_notes = o.include_genre_notes
    if (typeof o.engine_model === 'string') out.engine_model = o.engine_model
    return out
  } catch {
    return {}
  }
}

// Estimates can be off by about a quarter, and nothing stops a run at its estimate, so the question
// compares what the run may cost, not its likely cost.
const ESTIMATE_MARGIN = 1.25

/**
 * The question asked before a Translate run that may cost more than the amount that asks first, else null.
 * `settingUsd` is Settings > Costs' "Confirm Translate runs above"; when the server's amount is lower, it
 * is a tenth of what is left of the monthly cap, and the question says so rather than naming a figure
 * nobody set. A run the monthly cap refuses is left to the server's own refusal instead of a question.
 */
export function confirmRunText(e: TranslateRunEstimate, settingUsd: number): string | null {
  const above = e.confirm_above_usd ?? null
  if (above === null || e.free || e.estimated_usd === null || e.monthly_refusal) return null
  const likely = e.estimated_usd + (e.alignment_check_usd ?? 0)
  const most = likely * ESTIMATE_MARGIN
  if (most <= above) return null
  const why = above < settingUsd ? ' (a tenth of what is left of the monthly cap)' : ''
  return `This run may cost up to $${most.toFixed(2)} (likely about $${likely.toFixed(2)}). Runs that may cost more than $${above.toFixed(2)}${why} ask first.`
}

// With "Review glossary before translating" on, the button first scans.
export function translateButtonLabel(scanFirst: boolean, lineCount: number): string {
  return scanFirst ? 'Scan glossary, then translate' : `Translate ${lineCount} line${lineCount === 1 ? '' : 's'}`
}

// The run options the owner last chose for a title, kept in the per-drama
// draft store (hooks/useStageDraft, stage "translate") so a discarded or
// reloaded tab doesn't reset them. Only plain choices are stored (never keys),
// and the transient ones (re-translate existing and its confirmation) are
// left out so a reload can't arm a destructive run.
export const TRANSLATE_DRAFT_STAGE = 'translate'

type SavedForm = Omit<RunForm, 'force' | 'forceConfirmed' | 'female_pronouns' | 'genre_notes' | 'memory_examples'>

interface RunOptions {
  v: number
  form: SavedForm
  // The title's saved engine when this was written: if the server's has
  // changed since (tier or preset applied elsewhere), the engine choices are stale.
  baseEngine: string
  reviewFirst: boolean
}

/**
 * What the draft keeps of the form: the plain choices, never the destructive switches.
 * A batch size typed equal to the engine's default is kept as blank, so the default
 * can change later without leaving an old value behind.
 */
export function runOptionsDraft(
  o: { form: RunForm; baseEngine: string; reviewFirst: boolean },
  engineDefaultBatch?: number,
): RunOptions {
  const { force: _force, forceConfirmed: _confirmed, female_pronouns: _fp, genre_notes: _gn, memory_examples: _me, ...form } = o.form
  if (engineDefaultBatch !== undefined && form.batch_size.trim() === String(engineDefaultBatch)) form.batch_size = ''
  return { v: RUN_OPTIONS_VERSION, form, baseEngine: o.baseEngine, reviewFirst: o.reviewFirst }
}

const str = (v: unknown): string | undefined => (typeof v === 'string' ? v : undefined)

// An integer string within [min, max]: a stored number out of range is
// clamped, anything that isn't a whole number falls back.
function clampInt(raw: unknown, min: number, max: number, fallback: string): string {
  const t = typeof raw === 'string' || typeof raw === 'number' ? String(raw).trim() : ''
  if (!/^\d+$/.test(t)) return fallback
  return String(Math.min(max, Math.max(min, Number(t))))
}

// Overlay the draft's options (`o`, the stored record or null) on `base` (the
// form initialForm built), keeping only values this server still offers. The
// toggles the title saves on the server (she/her, genre notes) always come
// from `base`.
export function restoreRunOptions(
  o: Record<string, unknown> | null,
  base: RunForm,
  c: TranslateRunConfig,
): { form: RunForm; reviewFirst: boolean } {
  const none = { form: base, reviewFirst: false }
  if (!o || !('form' in o)) return none
  const s = (o.form && typeof o.form === 'object' ? o.form : {}) as Record<string, unknown>
  const f: RunForm = { ...base }
  const engines = c.engines ?? []
  const supported = c.bulk_supported_engines ?? []

  const engineFresh = o.baseEngine === c.translation_engine
  const savedEngine = str(s.engine)
  if (engineFresh && savedEngine !== undefined && (savedEngine === '' || engines.some((e) => e.name === savedEngine))) {
    f.engine = savedEngine
    const models = engines.find((e) => e.name === (savedEngine || c.translation_engine))?.models ?? []
    const m = str(s.model)
    f.model = m && models.includes(m) ? m : base.engine === savedEngine ? base.model : ''
    const eff = savedEngine || c.translation_engine
    const reflect = false // "Check and revise" was removed; a saved value is read as off
    const bulk = !reflect && s.bulk === true && bulkAvailable(eff, supported)
    f.reflect = reflect
    f.bulk = bulk
    if (!reflect && !bulk && Array.isArray(s.fallbacks)) {
      const fb: string[] = []
      for (const e of s.fallbacks) {
        if (typeof e === 'string' && engines.some((x) => x.name === e) && e !== eff && !fb.includes(e) && sameEngineKind(e, eff)) fb.push(e)
      }
      f.fallbacks = fb.slice(0, MAX_FALLBACKS)
    }
  }

  const style = str(s.style_preset)
  if (style && c.style_presets.some((p) => p.key === style)) f.style_preset = style
  const locale = str(s.locale)
  if (locale && c.locales.includes(locale)) f.locale = locale
  const note = str(s.style_note)
  if (note !== undefined && note.length <= 4000) f.style_note = note
  const batch = s.batch_size === '' ? '' : clampInt(s.batch_size, BATCH_SIZE_MIN, BATCH_SIZE_MAX, base.batch_size)
  const outdated = o.v !== RUN_OPTIONS_VERSION && SUPERSEDED_BATCH_DEFAULTS.includes(batch)
  // A value equal to today's default is the default, not a choice to keep.
  f.batch_size = outdated || batch === String(defaultBatchSize(c, f)) ? base.batch_size : batch
  f.context_window = clampInt(s.context_window, CONTEXT_MIN, CONTEXT_MAX, base.context_window)
  f.context_window_ahead = clampInt(s.context_window_ahead, CONTEXT_MIN, CONTEXT_MAX, base.context_window_ahead)
  const cap = str(s.cost_cap)
  if (cap !== undefined && (cap.trim() === '' || parseCap(cap) !== null)) f.cost_cap = cap

  return { form: f, reviewFirst: o.reviewFirst === true }
}

// The batch size the server uses for this form's engine and model while the
// batch size field is blank.
export function defaultBatchSize(c: TranslateRunConfig, f: RunForm): number {
  const byModel = c.batch_size_defaults?.[f.engine || c.translation_engine]
  return byModel?.[f.model] ?? byModel?.[''] ?? c.defaults.batch_size
}

// Set when the batch size field holds a number other than the engine's
// default, so the form can say whose choice it is and offer the default back.
export function batchOverride(c: TranslateRunConfig, f: RunForm): { value: string; engineDefault: number } | null {
  const value = f.batch_size.trim()
  const engineDefault = defaultBatchSize(c, f)
  return value !== '' && Number(value) !== engineDefault ? { value, engineDefault } : null
}

// A preset value only applies when this server still offers it. Without a
// preset the toggles start as the Workspace checkboxes did: she/her off,
// genre notes on (also the API's default when they are omitted).
export function initialForm(c: TranslateRunConfig, preset: PresetStart = {}): RunForm {
  const style = preset.style_preset && c.style_presets.some((p) => p.key === preset.style_preset)
    ? preset.style_preset
    : c.default_style_preset
  // Then the Settings default English variant, then en-US.
  const fallbackLocale = c.default_locale && c.locales.includes(c.default_locale) ? c.default_locale : 'en-US'
  const locale = preset.locale && c.locales.includes(preset.locale)
    ? preset.locale
    : c.locales.includes(fallbackLocale) ? fallbackLocale : (c.locales[0] ?? 'en-US')
  const defaultModels = c.engines?.find((e) => e.name === c.translation_engine)?.models ?? []
  const model = preset.engine_model && defaultModels.includes(preset.engine_model) ? preset.engine_model : ''
  return {
    engine: '',
    model,
    style_preset: style,
    style_note: c.default_style_note ?? '',
    locale,
    // Blank = the default for the chosen engine, which the server applies.
    batch_size: '',
    context_window: String(c.defaults.context_window),
    context_window_ahead: String(c.defaults.context_window_ahead),
    cost_cap: '',
    fallbacks: [],
    force: false,
    forceConfirmed: false,
    reflect: false,
    bulk: false,
    // The title's saved choice first (what every run, retry and AI action
    // uses), then a preset's value, then the API defaults.
    female_pronouns: c.default_female_pronouns ?? preset.default_female_pronouns ?? false,
    genre_notes: c.include_genre_notes ?? preset.include_genre_notes ?? true,
    memory_examples: false,
    chapter_from: '',
    chapter_to: '',
  }
}

export const CHAPTER_RANGE_MESSAGE = 'Chapters must be whole numbers from 1, and the first cannot be after the last.'

/** {} for no choice (all chapters), the chosen bounds, or null when a box holds something else. */
export function chapterRange(from: string, to: string): { chapter_from?: number; chapter_to?: number } | null {
  const a = from.trim() === '' ? undefined : intIn(from, 1, 100000)
  const b = to.trim() === '' ? undefined : intIn(to, 1, 100000)
  if (a === null || b === null || (a !== undefined && b !== undefined && a > b)) return null
  return { ...(a !== undefined ? { chapter_from: a } : {}), ...(b !== undefined ? { chapter_to: b } : {}) }
}

function intIn(raw: string, min: number, max: number): number | null {
  const t = raw.trim()
  if (!/^\d+$/.test(t)) return null
  const n = Number(t)
  return n >= min && n <= max ? n : null
}

// undefined = blank (no cap), null = invalid, number = a valid cap.
export function parseCap(raw: string): number | null | undefined {
  const t = raw.trim()
  if (t === '') return undefined
  const n = Number(t)
  return Number.isFinite(n) && n >= 0 ? n : null
}

export function validateRun(
  f: RunForm,
  defaultEngine: string,
  bulkSupported: string[] = [],
): string | null {
  const eff = f.engine || defaultEngine
  if (f.reflect && !reflectAvailable(eff)) return `${eff} cannot run Reflect.`
  if (f.bulk && !bulkAvailable(eff, bulkSupported)) return 'Bulk needs Claude, Gemini or DeepSeek.'
  if (f.bulk && f.reflect && !bulkReflectAvailable(eff, bulkSupported)) return 'Bulk Reflect needs Claude or Gemini.'
  if ((f.bulk || f.reflect) && f.fallbacks.length) return 'Fallback engines only apply to a normal run.'
  if (f.batch_size.trim() !== '' && intIn(f.batch_size, BATCH_SIZE_MIN, BATCH_SIZE_MAX) === null)
    return `Batch size must be a whole number, ${batchSizeRange()}.`
  if (intIn(f.context_window, CONTEXT_MIN, CONTEXT_MAX) === null)
    return `Context window must be a whole number, ${contextRange()}.`
  if (intIn(f.context_window_ahead, CONTEXT_MIN, CONTEXT_MAX) === null)
    return `Context window ahead must be a whole number, ${contextRange()}.`
  if (parseCap(f.cost_cap) === null) return 'Cost cap must be a number of dollars, 0 or more.'
  if (f.style_note.length > 4000) return 'Style note is too long (4000 characters at most).'
  if (f.fallbacks.length > MAX_FALLBACKS) return `At most ${MAX_FALLBACKS} fallback engines.`
  if (f.fallbacks.some((e) => !e)) return 'Choose an engine for every fallback slot or remove it.'
  const chain = [eff, ...f.fallbacks]
  if (new Set(chain).size !== chain.length) return 'An engine cannot appear twice in the fallback chain.'
  if (fallbackKindMismatch(eff, f.fallbacks)) return FALLBACK_KIND_MESSAGE
  const chapters = chapterRange(f.chapter_from, f.chapter_to)
  if (chapters === null) return CHAPTER_RANGE_MESSAGE
  if (f.force && !f.forceConfirmed) return 'Tick the confirmation box to replace existing English text.'
  return null
}

// Call only after validateRun returned null. line_ids is left out on purpose.
/** A member's run (owner decision 2026-11-24: their settings are chosen for them): no engine, model, fallback, Bulk or
 * Reflect from this form, so the server runs the title's default, or Ollama when that is one their account may not use. */
export function memberRunForm(f: RunForm): RunForm {
  return { ...f, engine: '', model: '', fallbacks: [], bulk: false, reflect: false }
}

/** The engine a member's run will use, mirroring api.auth.engine_for_caller: the default when their account may use it. */
export function memberEngine(defaultEngine: string, engines: { name: string; free: boolean }[], holdsPaid: boolean): string {
  return holdsPaid || defaultEngine === 'ollama' || engines.find((e) => e.name === defaultEngine)?.free ? defaultEngine : 'ollama'
}

export function buildRunBody(f: RunForm): TranslateRunStartBody {
  const cap = parseCap(f.cost_cap)
  const chain: FallbackEngine[] = f.fallbacks.map((engine) => ({ engine }))
  return {
    ...(f.engine ? { engine: f.engine } : {}),
    ...(f.model ? { model: f.model } : {}),
    ...(f.style_preset ? { style_preset: f.style_preset } : {}),
    style_note: f.style_note,
    locale: f.locale,
    force_retranslate: f.force && f.forceConfirmed,
    context_window: Number(f.context_window),
    context_window_ahead: Number(f.context_window_ahead),
    ...(f.batch_size.trim() !== '' ? { batch_size: Number(f.batch_size) } : {}),
    ...(typeof cap === 'number' ? { job_cost_cap_usd: cap } : {}),
    ...(chain.length ? { fallback_chain: chain } : {}),
    ...(f.reflect ? { reflect: true } : {}),
    ...(f.bulk ? { bulk: true } : {}),
    default_female_pronouns: f.female_pronouns,
    include_genre_notes: f.genre_notes,
    ...(f.memory_examples ? { memory_examples: true } : {}),
    ...(chapterRange(f.chapter_from, f.chapter_to) ?? {}),
  }
}

// null while the cap field is invalid (no estimate is requested then).
export function buildEstimateParams(f: RunForm): EstimateParams | null {
  const cap = parseCap(f.cost_cap)
  if (cap === null) return null
  return {
    engine: f.engine || undefined,
    model: f.model || undefined,
    force_retranslate: f.force && f.forceConfirmed,
    job_cost_cap_usd: cap,
    ...(f.reflect ? { reflect: true } : {}),
    ...(f.bulk ? { bulk: true } : {}),
    ...(f.style_preset ? { style_preset: f.style_preset } : {}),
    ...(chapterRange(f.chapter_from, f.chapter_to) ?? {}),
    // Only a valid size: a half-typed one must not turn the estimate into a 422.
    ...(intIn(f.batch_size, BATCH_SIZE_MIN, BATCH_SIZE_MAX) !== null ? { batch_size: Number(f.batch_size) } : {}),
  }
}

// Added by the Translate stage alone. Of the other runs built from this form, the server decides about
// Checked lines for the glossary re-translate, and a retry of failed lines replaces them.
export function withKeepChecked<T extends { force_retranslate?: boolean }>(request: T, keep: boolean): T & { keep_checked?: boolean } {
  return request.force_retranslate && keep ? { ...request, keep_checked: true } : request
}

/** The confirmation beside "Re-translate existing". Counts are of the whole title, so a chapter range gets none. */
export function replaceConfirmText(c: Pick<TranslateRunConfig, 'translated_count' | 'checked_count'>, keep: boolean, chaptersOnly: boolean): string {
  const lines = (n: number) => `${n} line${n === 1 ? '' : 's'}`
  const snapshot = '(a snapshot is saved first)'
  if (chaptersOnly) {
    return `I understand this replaces existing English in the chosen chapters${keep ? '; Checked lines are kept' : ', Checked lines included'} ${snapshot}`
  }
  const checked = c.checked_count
  const translated = c.translated_count
  const checkedLines = `${checked} Checked line${checked === 1 ? '' : 's'}`
  if (!keep) return `I understand this replaces existing English on ${lines(translated)}${checked ? `, including ${checkedLines}` : ''} ${snapshot}`
  return `I understand this replaces existing English on ${lines(translated - checked)}${checked ? `; ${checkedLines} ${checked === 1 ? 'is' : 'are'} kept` : ''} ${snapshot}`
}

// What a shown estimate was made for: an estimate is hidden once the form no longer matches it.
export function estimateKeyFor(f: RunForm, keepChecked = false): string | null {
  const params = buildEstimateParams(f)
  return params ? JSON.stringify(withKeepChecked(params, keepChecked)) : null
}

// A monthly cap of 0 (or less) means "no cap" (engine_backends.pricing.resolve_cost_cap),
// so it must not read as "$X of $0.00", which looks like the cap was reached.
export function monthSpendText(spend: number, cap: number): string {
  return cap > 0
    ? `Spend this month: $${spend.toFixed(2)} of $${cap.toFixed(2)}.`
    : `Spent this month: $${spend.toFixed(2)} (no monthly cap).`
}

// One entry per line; blanks dropped, duplicates removed, order kept.
export function splitLines(raw: string): string[] {
  return [...new Set(raw.split('\n').map((s) => s.trim()).filter(Boolean))]
}

// Fill the form from an applied workflow tier (engine, model and Reflect). The engine is
// set explicitly (the drama's saved engine changed on the server, so the
// loaded config's default is stale). A model the engine doesn't list falls
// back to the engine default. Bulk is kept only if it still fits; nothing else
// (style, locale, toggles, fallbacks) changes, and no run is started.
export function applyTierToForm(f: RunForm, t: WorkflowTierApplied, c: TranslateRunConfig): RunForm {
  const engine = t.translation_engine
  const models = c.engines?.find((e) => e.name === engine)?.models ?? []
  const model = t.engine_model && models.includes(t.engine_model) ? t.engine_model : ''
  const reflect = false // a preset's Reflect is ignored: the option was removed
  const supported = c.bulk_supported_engines ?? []
  const bulk = f.bulk && (reflect ? bulkReflectAvailable(engine, supported) : bulkAvailable(engine, supported))
  return { ...f, engine, model, reflect, bulk }
}

// After "Apply tier" the drama's saved engine is the tier's, so the loaded
// config's default is stale: "Default (...)", validation and a preset saved
// with Default selected must all use the new engine.
export function withSavedEngine(c: TranslateRunConfig, t: WorkflowTierApplied): TranslateRunConfig {
  return c.translation_engine === t.translation_engine ? c : { ...c, translation_engine: t.translation_engine }
}

// " Left out for this title's language: beam size, ..." (empty when nothing was skipped).
export function skippedNote(keys: string[] | undefined): string {
  return keys?.length ? ` Left out because they don't suit this title's language: ${keys.map((k) => k.replace(/_/g, ' ')).join(', ')}.` : ''
}

/** The form a run started outside the Translate stage uses: this browser's old preset, then the title's saved start. */
export function savedRunForm(c: TranslateRunConfig, dramaId: number): RunForm {
  return applyStartToForm(initialForm(c, loadPresetStart(dramaId)), c.translate_start, c)
}

/** The estimate for a Review redo of `lineIds` (every line when empty), priced with the Style and batch size that run uses. */
export function savedRunEstimateParams(
  c: TranslateRunConfig, dramaId: number, engine: string, model: string, lineIds: number[],
): EstimateParams {
  const f = savedRunForm(c, dramaId)
  return {
    engine: engine || undefined, model: model || undefined, force_retranslate: true,
    style_preset: f.style_preset,
    ...(intIn(f.batch_size, BATCH_SIZE_MIN, BATCH_SIZE_MAX) !== null ? { batch_size: Number(f.batch_size) } : {}),
    ...(lineIds.length ? { line_ids: lineIds } : {}),
  }
}

// Overlay the Translate form values a profile left on the title (the server's
// translate_start, or an applied profile's options) on `f`. Each value applies only
// when this server still offers it and the engine can run it, as for a remembered
// form (restoreRunOptions); nothing here starts a run.
export function applyStartToForm(
  f: RunForm,
  start: (ProfileOptions & { style_preset?: string; engine_model?: string }) | null | undefined,
  c: TranslateRunConfig,
): RunForm {
  if (!start) return f
  const out: RunForm = { ...f }
  const eff = out.engine || c.translation_engine
  const engines = c.engines ?? []
  const supported = c.bulk_supported_engines ?? []
  if (start.style_preset && c.style_presets.some((p) => p.key === start.style_preset)) out.style_preset = start.style_preset
  if (start.engine_model && !f.model && (engines.find((e) => e.name === eff)?.models ?? []).includes(start.engine_model)) {
    out.model = start.engine_model
  }
  if (typeof start.style_note === 'string' && start.style_note.length <= 4000) out.style_note = start.style_note
  if (start.locale && c.locales.includes(start.locale)) out.locale = start.locale
  if (typeof start.batch_size === 'number') out.batch_size = clampInt(start.batch_size, BATCH_SIZE_MIN, BATCH_SIZE_MAX, out.batch_size)
  if (typeof start.context_window === 'number') out.context_window = clampInt(start.context_window, CONTEXT_MIN, CONTEXT_MAX, out.context_window)
  if (typeof start.context_window_ahead === 'number') {
    out.context_window_ahead = clampInt(start.context_window_ahead, CONTEXT_MIN, CONTEXT_MAX, out.context_window_ahead)
  }
  if (typeof start.cost_cap === 'number') out.cost_cap = String(start.cost_cap)
  const reflect = false // a remembered Reflect run is read as off
  const bulk = !reflect && start.bulk === true && bulkAvailable(eff, supported)
  if (start.reflect !== undefined) out.reflect = reflect
  if (start.bulk !== undefined) out.bulk = bulk
  if (!out.reflect && !out.bulk && Array.isArray(start.fallback_engines)) {
    const fb: string[] = []
    for (const e of start.fallback_engines) {
      if (engines.some((x) => x.name === e) && e !== eff && !fb.includes(e) && sameEngineKind(e, eff)) fb.push(e)
    }
    out.fallbacks = fb.slice(0, MAX_FALLBACKS)
  }
  // An older preset's toggles: the title's own saved choice still wins.
  if (typeof start.default_female_pronouns === 'boolean' && c.default_female_pronouns == null) out.female_pronouns = start.default_female_pronouns
  if (typeof start.include_genre_notes === 'boolean' && c.include_genre_notes == null) out.genre_notes = start.include_genre_notes
  return out
}

// Fill the form from an applied preset (style, locale and toggles). With an engine
// the preset's engine is set explicitly (the drama's saved engine changed on
// the server) and its model is kept only if that engine lists it; without
// one the engine and model stay as they are. Values this server no longer
// offers are skipped. Reflect/Bulk are kept only if they still fit. Nothing
// else changes and no run is started.
export function applyPresetToForm(f: RunForm, p: TranslatePresetApplied, c: TranslateRunConfig): RunForm {
  const engine = p.translation_engine || f.engine
  const eff = engine || c.translation_engine
  const models = c.engines?.find((e) => e.name === eff)?.models ?? []
  const model = p.translation_engine
    ? (p.engine_model && models.includes(p.engine_model) ? p.engine_model : '')
    : f.model
  const style = p.style_preset && c.style_presets.some((s) => s.key === p.style_preset) ? p.style_preset : f.style_preset
  const locale = p.locale && c.locales.includes(p.locale) ? p.locale : f.locale
  const supported = c.bulk_supported_engines ?? []
  const reflect = false
  const bulk = f.bulk && (reflect ? bulkReflectAvailable(eff, supported) : bulkAvailable(eff, supported))
  return applyStartToForm({
    ...f,
    engine,
    model,
    style_preset: style,
    locale,
    reflect,
    bulk,
    female_pronouns: p.default_female_pronouns,
    genre_notes: p.include_genre_notes,
  }, p.options, c)
}

// After a preset with an engine is applied, the drama's saved engine is the preset's.
export function withPresetEngine(c: TranslateRunConfig, p: TranslatePresetApplied): TranslateRunConfig {
  const e = p.translation_engine
  return !e || c.translation_engine === e ? c : { ...c, translation_engine: e }
}

// Warn that Ollama can't be reached, only when the engine in use
// is Ollama and the server actually checked and got no answer. null/undefined
// means not checked (the drama's saved engine isn't Ollama), so no warning.
// A warning only: Translate stays enabled, so the server's own error is the final word.
export function ollamaWarning(effEngine: string, reachable: boolean | null | undefined): boolean {
  return effEngine === 'ollama' && reachable === false
}

// The guidance text for a style key ('' when the server sent none).
export function styleGuidance(c: TranslateRunConfig, key: string): string {
  return c.style_presets.find((s) => s.key === key)?.guidance ?? ''
}

export const PRESET_NAME_MAX = 100

export function validatePresetName(name: string): string | null {
  const t = name.trim()
  if (!t) return 'Give the preset a name.'
  if (t.length > PRESET_NAME_MAX) return `A preset name is at most ${PRESET_NAME_MAX} characters.`
  return null
}

// Everything "Save as profile" captures from the Translate form: engine, model, style, the
// two prompt toggles and the run options (style note, batch size, context window, cost cap,
// fallbacks, Reflect, bulk). A blank model means the engine default and is saved
// as null. The English variant is not saved: a profile never carries it. Transcribe options
// are not on this form; they are added when the profile is edited in Library Tools.
export function buildPresetBody(
  f: RunForm,
  defaultEngine: string,
  name: string,
  overwrite = false,
): TranslatePresetBody {
  const options: ProfileOptions = {
    reflect: f.reflect,
    bulk: f.bulk,
  }
  if (f.style_note.trim()) options.style_note = f.style_note.trim()
  const batch = intIn(f.batch_size, BATCH_SIZE_MIN, BATCH_SIZE_MAX)
  if (batch !== null) options.batch_size = batch
  const before = intIn(f.context_window, CONTEXT_MIN, CONTEXT_MAX)
  if (before !== null) options.context_window = before
  const ahead = intIn(f.context_window_ahead, CONTEXT_MIN, CONTEXT_MAX)
  if (ahead !== null) options.context_window_ahead = ahead
  const cap = parseCap(f.cost_cap)
  if (typeof cap === 'number') options.cost_cap = cap
  if (f.fallbacks.length) options.fallback_engines = f.fallbacks
  return {
    name: name.trim(),
    translation_engine: f.engine || defaultEngine,
    engine_model: f.model || null,
    style_preset: f.style_preset || null,
    locale: null,
    default_female_pronouns: f.female_pronouns,
    include_genre_notes: f.genre_notes,
    options,
    ...(overwrite ? { overwrite: true } : {}),
  }
}

// The notice for the last run's failed batches. Line numbers
// are 1-based and de-duplicated; tolerant of a malformed stored record
// (the API passes the stored JSON through as-is).
interface FailedBatches {
  batches: number
  lineNumbers: number[]
  reasons: string[]
}

export function failedBatches(errors: unknown): FailedBatches | null {
  if (!Array.isArray(errors) || errors.length === 0) return null
  const nums = new Set<number>()
  const reasons: string[] = []
  for (const e of errors) {
    if (!e || typeof e !== 'object') continue
    const { lines, error } = e as { lines?: unknown; error?: unknown }
    if (Array.isArray(lines)) for (const i of lines) if (Number.isInteger(i) && i >= 0) nums.add(i + 1)
    if (typeof error === 'string' && error.trim() && !reasons.includes(error.trim())) reasons.push(error.trim())
  }
  return { batches: errors.length, lineNumbers: [...nums].sort((a, b) => a - b), reasons }
}

// "1-3, 7, 9-10" so a long failure list stays one short line.
export function lineRanges(nums: number[]): string {
  const out: string[] = []
  for (let i = 0; i < nums.length; ) {
    let j = i
    while (j + 1 < nums.length && nums[j + 1] === nums[j] + 1) j++
    out.push(j === i ? String(nums[i]) : `${nums[i]}-${nums[j]}`)
    i = j + 1
  }
  return out.join(', ')
}
