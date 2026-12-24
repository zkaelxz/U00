import { ApiError, hasStatus } from '../../../../api/client'
import type { ResegmentPreview, ResplitResult, ResplitSensitivity } from '../../../../types/restructure'
import type { TranslateEngine } from '../../../../types/translate'
import type { TranslateRunConfig } from '../../../../types/translateStage'
import { humanize } from '../../../../components/labels'
import { reflectAvailable } from '../../translateForm'
import { spendText } from './reviewResults'
import { formatTenths } from './reviewLogic'
import { plural } from '../../../../labels'
import { lineNumber } from '../../../../lineNumber'


export const JOB_RUNNING_MESSAGE = 'A job is running on this title. Structure edits wait until it finishes.'

export function resegmentSummary(p: ResegmentPreview): string {
  const notes = `${p.notes} note${p.notes === 1 ? '' : 's'}`
  return `${p.line_count_before} → ${p.line_count_after} lines; ${p.changed.length} change; ${p.translated} translated, ${p.flagged} flagged, ${notes} would be split`
}

/** "Split 31 lines into 118; speakers re-assigned" from a re-split summary. */
export function resplitSummary(r: Partial<ResplitResult>): string {
  const n = r.split_lines ?? 0
  if (n === 0) return r.note || 'No line is over the length limits. Nothing changed.'
  const pieces = (r.line_count ?? 0) - (r.lines_before ?? 0) + n
  const parts = [`Split ${n} line${n === 1 ? '' : 's'} into ${pieces}`]
  if (r.timing === 'aligned') parts.push(`${r.aligned_lines ?? 0} timed from the audio`)
  if (r.speakers_reassigned) parts.push('speakers re-assigned')
  if (r.cleared_translations) parts.push(`${r.cleared_translations} translation${r.cleared_translations === 1 ? '' : 's'} cleared`)
  return parts.join('; ') + '.' + (r.note ? ` ${r.note}` : '')
}

export const RESPLIT_SENSITIVITIES: { value: ResplitSensitivity; label: string }[] = [
  { value: 'more', label: 'More' },
  { value: 'sentence', label: 'Sentence by sentence' },
]

/** Packages "More" needs to cut Chinese or Japanese lines at word boundaries; Korean and the rest need none. */
const WORD_SPLITTER_PACKAGES: Record<string, string[]> = { zh: ['jieba'], ja: ['sudachipy', 'sudachidict_core'] }

export function wordSplitterPackages(language: string | null | undefined): string[] {
  return WORD_SPLITTER_PACKAGES[language ?? ''] ?? []
}

/** What the one-click "Split long lines" uses until Settings > Timing and splitting says otherwise. */
export const QUICK_SPLIT_DEFAULTS = { seconds: 12, chars: 40 }

/** The one-click split's limits from the saved preferences; anything missing or unusable keeps the defaults. */
export function quickSplitLimits(prefs: { quick_split_seconds?: number; split_max_cjk_chars?: number } | null | undefined) {
  const num = (v: unknown, fallback: number) => (typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : fallback)
  return {
    seconds: num(prefs?.quick_split_seconds, QUICK_SPLIT_DEFAULTS.seconds),
    chars: num(prefs?.split_max_cjk_chars, QUICK_SPLIT_DEFAULTS.chars),
  }
}

export function quickSplitHelp(limits: { seconds: number; chars: number }): string {
  return `Splits every line over about ${limits.seconds} seconds or ${limits.chars} characters at sentence ends, then commas, then the longest pauses (evenly by length, flagged approximate, if there is nothing else), and re-times the pieces from the audio.`
}

/** Seconds offered for "Also split by duration"; null keeps the preset's own limit. */
export const RESPLIT_DURATION_CAPS = [5, 10, 15, 20]

// The Re-split options' draft (hooks/useStageDraft, stage "review.resplit");
// capSec 0 means the preset's own duration limit.
export const RESPLIT_DRAFT_STAGE = 'review.resplit'
export const RESPLIT_DRAFT_SHAPE = { align: false, sensitivity: '', capSec: 0 }

/** "Preview: 31 lines would be split into 118." from a dry-run result. */
export function resplitPreviewSummary(r: Partial<ResplitResult>): string {
  const n = r.split_lines ?? 0
  if (n === 0) return r.note || 'Preview: no line would be split.'
  const cleared = r.cleared_translations
    ? ` ${r.cleared_translations} translation${r.cleared_translations === 1 ? '' : 's'} would be cleared.`
    : ''
  return `Preview: ${n} line${n === 1 ? '' : 's'} would be split into ${r.pieces ?? 0}.${cleared}`
}

export const SHOWN_RESPLIT_CUTS = 20

export interface ResplitCutRow {
  key: number
  number: number
  // Where each new piece would start, so the cut can be found on the waveform.
  at: string
  pieces: string
}

/** A dry run's planned cuts as short rows (the first `limit`), and how many lines are left out. */
export function resplitCutRows(cuts: ResplitResult['cuts'] | undefined, limit = SHOWN_RESPLIT_CUTS): { rows: ResplitCutRow[]; more: number } {
  const all = cuts ?? []
  const rows = all.slice(0, limit).map((c) => ({
    key: c.line_id,
    number: lineNumber(c.idx),
    at: c.pieces.slice(1).map((p) => formatTenths(p.start)).join(', '),
    pieces: c.pieces.map((p) => p.text).join(' | '),
  }))
  return { rows, more: all.length - rows.length }
}

/** The server asks for confirm=true when a long line already has English. */
export function resplitNeedsConfirm(e: unknown): boolean {
  return hasStatus(e, 422) && /confirm/i.test(e.message)
}

// Translation-only engines cannot suggest split points (the server refuses
// them). The engine list carries no flag for this, so the Translate stage's
// own list of such engines is reused.
export function canResegmentWith(engine: string): boolean {
  return reflectAvailable(engine)
}

export function resegmentEngines(engines: TranslateEngine[]): TranslateEngine[] {
  return engines.filter((e) => canResegmentWith(e.name))
}

/** Before starting: what running the preview costs, with this month's spend when known. */
export function resegmentCostNote(
  config: Pick<TranslateRunConfig, 'engines' | 'month_spend' | 'monthly_cap_usd' | 'cap_applies_by_engine'> | null,
  engine: string,
): string {
  const info = config?.engines.find((e) => e.name === engine)
  if (info?.free) return `${info.label} is free to run.`
  if (info?.price_unknown) return "A paid AI call. Baihe doesn't know this server's prices, so it isn't counted toward the monthly cap."
  if (!config) return 'A paid AI call, counted toward the monthly spending cap.'
  const spent = spendText(config.month_spend, config.monthly_cap_usd)
  return config.cap_applies_by_engine[engine] === false
    ? `An AI call; this engine is not counted toward the monthly cap. ${spent}`
    : `A paid AI call, counted toward the monthly spending cap. ${spent}`
}

// The preview carries no cost figure; the call is logged with the drama's usage.
export const RESEGMENT_COST_RECORDED = 'The AI cost is logged with this title’s usage (Library → Cost by title).'

/** What applying drops on the lines being split. */
export function droppedText(p: Pick<ResegmentPreview, 'translated' | 'flagged' | 'notes'>): string {
  const parts = [
    p.translated ? plural(p.translated, 'translation') : '',
    p.flagged ? plural(p.flagged, 'flag') : '',
    p.notes ? plural(p.notes, 'note') : '',
  ].filter(Boolean)
  if (parts.length === 0) return 'Lines long enough to split carry translations, flags or notes; any line that is split loses them.'
  const list = parts.length === 1 ? parts[0] : `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}`
  return `${list} on the lines being split will be dropped.`
}

export function llmPreviewSummary(p: ResegmentPreview & { engine: string }): string {
  const n = p.changed.length
  return `${p.line_count_before} → ${p.line_count_after} lines · ${n} line${n === 1 ? '' : 's'} split · by ${humanize('engine', p.engine)}`
}

const RESEGMENT_CONFIRM_MESSAGE =
  'Lines being split now carry translations, flags or notes, which would be dropped. Type the word to apply anyway.'

export const RESEGMENT_PREVIEW_AGAIN = 'The lines changed since this preview. Preview again.'

const RESEGMENT_PREVIEW_GONE = 'This preview is no longer on the server. Preview again.'

type LlmApplyProblem = 'confirm' | 'changed' | 'gone' | 'job'

/**
 * Why applying the AI preview was refused, from the start request's error or
 * the apply job's error text; null = show the error as it is.
 */
export function llmApplyProblem(e: unknown): LlmApplyProblem | null {
  if (typeof e === 'string') {
    if (/confirm/i.test(e)) return 'confirm'
    if (/changed since the preview/i.test(e)) return 'changed'
    return null
  }
  if (!(e instanceof ApiError)) return null
  if (e.status === 422 && /confirm/i.test(e.message)) return 'confirm'
  if (e.status === 404) return 'gone'
  if (e.status === 409) return /job|already running/i.test(e.message) ? 'job' : 'changed'
  return null
}

export function llmApplyProblemText(p: LlmApplyProblem): string {
  if (p === 'confirm') return RESEGMENT_CONFIRM_MESSAGE
  if (p === 'gone') return RESEGMENT_PREVIEW_GONE
  if (p === 'job') return JOB_RUNNING_MESSAGE
  return RESEGMENT_PREVIEW_AGAIN
}
