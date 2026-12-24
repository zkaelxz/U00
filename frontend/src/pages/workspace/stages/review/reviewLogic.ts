import { ApiError } from '../../../../api/client'
import type { SpeakerTimeSummary } from '../../../../types/workspace'
import type { JobLike } from '../../../../types/jobs'
import { JOB_RUNNING_MESSAGE } from './reviewResegment'
import type { LineFilter, LinePatch, ReviewLine, ReviewMatch, StepKind } from '../../../../types/review'
import { lineNumber } from '../../../../lineNumber'
import { formatClock } from '../../../../labels'

export const PAGE_SIZE = 40

export function formatTime(seconds: number): string {
  const m = Math.floor(seconds / 60)
  return `${m}:${(seconds - m * 60).toFixed(2).padStart(5, '0')}`
}

/** "1:02.5": the check queue's times, to the tenth. Cut, not rounded, so a line never reads as starting after it does. */
export function formatTenths(seconds: number): string {
  // Whole milliseconds first, so 62.57 (62.569999… as a float) still reads 1:02.5 and 0.3 reads 0:00.3.
  const tenths = Math.floor(Math.round(Math.max(0, seconds) * 1000) / 100)
  const m = Math.floor(tenths / 600)
  const s = tenths - m * 600
  return `${m}:${String(Math.floor(s / 10)).padStart(2, '0')}.${s % 10}`
}

// Characters per second of the translation, counted as subtitle_formats.reading_speed does
// (stripped length in code points over the duration). null when there is no text to read.
export function lineCps(line: { start: number; end: number; en: string }): number | null {
  const chars = [...(line.en || '').trim()].length
  return chars ? chars / Math.max(line.end - line.start, 0.01) : null
}

// The server's over-the-limit mark: it follows the title's reading-speed setting and dismissals.
export const READING_SPEED_FLAG = 'reading_speed'

// Whole seconds for a media duration ("24:10", "1:02:03").
export const formatDuration = (seconds: number) => (!Number.isFinite(seconds) || seconds < 0 ? '–' : formatClock(seconds))

export function pageCount(total: number, pageSize: number = PAGE_SIZE): number {
  return Math.max(1, Math.ceil(total / pageSize))
}

/** 1-based page holding the line at 0-based position `pos`. */
export function pageForPosition(pos: number, pageSize: number = PAGE_SIZE): number {
  return Math.floor(Math.max(0, pos) / pageSize) + 1
}

export const CONFLICT_MESSAGE = 'This line changed elsewhere. Reload and try again.'

// Stale ids from an apply, shown as the line numbers the user sees.
export function staleLabels(staleIds: number[], matches: ReviewMatch[]): string[] {
  return staleIds.map((id) => {
    const m = matches.find((x) => x.id === id)
    return m ? `#${lineNumber(m.idx)}` : `line id ${id}`
  })
}

// Ties the toolbar's button to the panel it opens.
export const REPLACE_PANEL_ID = 'review-findreplace'

/** What to put in Find when Find and replace opens: the searched words, or null to leave Find as it is. */
export function findSeed(search: string, find: string): string | null {
  const words = search.trim()
  return find === '' && words !== '' ? words : null
}

export const AI_STALE_MESSAGE = 'The line changed after this suggestion was made. Ask again.'

// A suggestion is applied like any other edit: only "en" is sent, with the
// value it was made against as the expected old value (a mismatch is a 409).
export function suggestionPatch(line: ReviewLine, suggestion: string): LinePatch | null {
  if (suggestion === line.en) return null
  return { en: suggestion, expected: { en: line.en } }
}

// The line's panel slot: the AI panel (LineAi) or a study tool (LineTools, R17-R18).
export type ToolMode = 'alternatives' | 'grammar'
export type PanelMode = 'improve' | 'explain' | ToolMode

export const isToolMode = (m: PanelMode): m is ToolMode =>
  m === 'alternatives' || m === 'grammar'

// The suggestion was made for current_en; if the row shows something else now
// it is stale and must not be applied.
export function suggestionIsStale(line: ReviewLine, currentEn: string): boolean {
  return line.en !== currentEn
}

// ---- active line and navigation ----

/** First flagged line, else first untranslated, else the first line. */
export function initialActiveId(lines: ReviewLine[]): number | null {
  const pick =
    lines.find((l) => l.flag) ?? lines.find((l) => l.zh.trim() && !l.en.trim()) ?? lines[0]
  return pick ? pick.id : null
}

/**
 * The line a load makes active when no move asked for one: the active line while it is still listed; on the list's
 * first load its starting line (`queue`: the check queue lists the riskiest line first, flagged or not, so its first
 * card); else the first line.
 */
export function ownActiveId(lines: ReviewLine[], cur: number | null, { first, queue }: { first: boolean; queue: boolean }): number | null {
  if (cur !== null && lines.some((l) => l.id === cur)) return cur
  if (first && !queue) return initialActiveId(lines)
  return lines[0]?.id ?? null
}

type Step = { id: number } | { page: 'next' | 'prev' } | null

/** The line `delta` rows away from `activeId`, or a page change at an edge. */
export function stepFrom(lines: ReviewLine[], activeId: number | null, delta: 1 | -1, canPage: { next: boolean; prev: boolean }): Step {
  if (lines.length === 0) return null
  const i = lines.findIndex((l) => l.id === activeId)
  if (i === -1) return { id: (delta > 0 ? lines[0] : lines[lines.length - 1]).id }
  const j = i + delta
  if (j >= 0 && j < lines.length) return { id: lines[j].id }
  if (delta > 0 && canPage.next) return { page: 'next' }
  if (delta < 0 && canPage.prev) return { page: 'prev' }
  return null
}

/** Next/previous flagged line on the page after `fromIndex` (-1 = from the edge). */
export function nextFlaggedId(lines: ReviewLine[], fromIndex: number, delta: 1 | -1): number | null {
  if (fromIndex === -1) {
    const pick = delta > 0 ? lines.find((l) => l.flag) : [...lines].reverse().find((l) => l.flag)
    return pick ? pick.id : null
  }
  for (let j = fromIndex + delta; j >= 0 && j < lines.length; j += delta) if (lines[j].flag) return lines[j].id
  return null
}

/** Next/previous translated, unchecked line in search results after `fromIndex` (-1 = from the edge). */
export function nextUnreviewedId(lines: ReviewLine[], fromIndex: number, delta: 1 | -1): number | null {
  const start = fromIndex === -1 ? (delta > 0 ? 0 : lines.length - 1) : fromIndex + delta
  for (let j = start; j >= 0 && j < lines.length; j += delta) if (isUnreviewed(lines[j])) return lines[j].id
  return null
}

/**
 * Where previous/next flagged looks (R08). A page of the "all" or "flagged"
 * view holds every flagged line near the start row, so it is searched first,
 * then the server from the page's edge. A page of a filtered view
 * ("untranslated") leaves flagged lines out, so the server is asked from the
 * focused row itself and none in between is skipped. `fromId` null = from
 * the far end.
 */
export function flaggedStep(
  lines: ReviewLine[],
  filter: LineFilter,
  fromIndex: number,
  delta: 1 | -1,
): { id: number } | { fromId: number | null } {
  if (filter !== 'all' && filter !== 'flagged' && fromIndex !== -1) return { fromId: lines[fromIndex].id }
  const id = nextFlaggedId(lines, fromIndex, delta)
  if (id !== null) return { id }
  const edge = delta > 0 ? lines[lines.length - 1] : lines[0]
  return { fromId: edge?.id ?? null }
}

// ---- structure edits ----

/** UTF-16 caret offset -> code-point offset (the server counts Python characters). */
export function codePointOffset(text: string, utf16Offset: number): number {
  return Array.from(text.slice(0, Math.max(0, utf16Offset))).length
}

/** The two pieces a split at code-point offset `at` makes. */
export function splitPieces(text: string, at: number): [string, string] {
  const chars = Array.from(text)
  return [chars.slice(0, at).join(''), chars.slice(at).join('')]
}

/** The translation pieces the server stores for a cut at `at`: it trims the
 *  first piece's end and the second piece's both ends (services/restructure_service.split_line). */
export function splitTranslationPieces(text: string, at: number): [string, string] {
  const [first, second] = splitPieces(text, at)
  return [first.trimEnd(), second.trim()]
}

/** `text` cut into runs, `unsure` for the words Whisper was unsure of. The spans are
 *  code-point offsets (the server counts Python characters); any that overlap an earlier
 *  one or fall outside the text are ignored rather than garbling it. */
export function unsurePieces(text: string, spans: ReadonlyArray<readonly [number, number]> | null | undefined): { text: string; unsure: boolean }[] {
  const chars = Array.from(text)
  const out: { text: string; unsure: boolean }[] = []
  let pos = 0
  for (const [a, b] of spans ?? []) {
    if (a < pos || b <= a || b > chars.length) continue
    if (a > pos) out.push({ text: chars.slice(pos, a).join(''), unsure: false })
    out.push({ text: chars.slice(a, b).join(''), unsure: true })
    pos = b
  }
  if (pos < chars.length || !out.length) out.push({ text: chars.slice(pos).join(''), unsure: false })
  return out
}

export function charCount(text: string): number {
  return Array.from(text).length
}

const BREAK_PUNCT = new Set(Array.from(',.!?;:，。！？；：、…'))

/**
 * Code-point offsets where a cut reads naturally: right after a space run or
 * punctuation, before the next word. A cut that would leave either piece empty
 * is never offered.
 */
export function cutBoundaries(text: string): number[] {
  const chars = Array.from(text)
  const out: number[] = []
  for (let k = 1; k < chars.length; k++) {
    const prev = chars[k - 1]
    if ((/\s/.test(prev) || BREAK_PUNCT.has(prev)) && !/\s/.test(chars[k])) out.push(k)
  }
  return out
}

/** The boundary nearest `target` (ties go earlier); `target` itself when the text has none. */
export function snapCut(text: string, target: number): number {
  const len = charCount(text)
  const clamped = Math.min(Math.max(1, target), Math.max(1, len - 1))
  let best = clamped
  let bestDist = Infinity
  for (const k of cutBoundaries(text)) {
    const d = Math.abs(k - clamped)
    if (d < bestDist) {
      best = k
      bestDist = d
    }
  }
  return best
}

/** Where to cut the translation so it breaks at the same fraction of the text as the source did. */
export function proportionalCut(zhLen: number, zhAt: number, en: string): number {
  const enLen = charCount(en)
  const frac = zhLen > 0 ? zhAt / zhLen : 0.5
  return snapCut(en, Math.round(enLen * frac))
}

/** The previous (-1) or next (1) boundary from `at`, or the line's edge when there is none. */
export function stepToBoundary(text: string, at: number, dir: -1 | 1): number {
  const bounds = cutBoundaries(text)
  const hit = dir === 1 ? bounds.find((k) => k > at) : [...bounds].reverse().find((k) => k < at)
  const len = charCount(text)
  return hit ?? (dir === 1 ? Math.max(1, len - 1) : 1)
}

/** A cut time in proportion to the text before the split (the server's default is similar). */
export function estimateSplitTime(line: Pick<ReviewLine, 'start' | 'end' | 'zh'>, at: number): number {
  const n = charCount(line.zh)
  const frac = n > 0 ? Math.min(1, Math.max(0, at / n)) : 0.5
  return Math.round((line.start + (line.end - line.start) * frac) * 100) / 100
}

/** Default timing for a line added after `line` (null = at the start), before `next`. */
export function gapForNewLine(line: Pick<ReviewLine, 'end'> | null, next: Pick<ReviewLine, 'start'> | null): { start: number; end: number } {
  const start = line ? line.end : 0
  const room = next ? next.start - start : Infinity
  const end = room >= 0.5 ? Math.min(start + 2, next ? next.start : start + 2) : start + 2
  return { start: round2(start), end: round2(end) }
}

const round2 = (n: number) => Math.round(n * 100) / 100

/**
 * Interim guard until a line-index endpoint exists: before a structure edit the
 * whole id list is re-read; the edit only goes ahead when the loaded page still
 * sits where it was (filter "all": same ids at the same positions; other views:
 * the same ids, still in the same order).
 */
export function pageStillMatches(allIds: number[], pageIds: number[], filter: LineFilter | 'search', page: number, pageSize: number = PAGE_SIZE): boolean {
  if (filter === 'all') {
    const start = (page - 1) * pageSize
    const slice = allIds.slice(start, start + pageIds.length)
    return slice.length === pageIds.length && slice.every((id, i) => id === pageIds[i])
  }
  let last = -1
  for (const id of pageIds) {
    const pos = allIds.indexOf(id)
    if (pos <= last) return false
    last = pos
  }
  return true
}

/** `count` adjacent ids starting at `fromId`, or null when there are not enough. */
export function adjacentRun(allIds: number[], fromId: number, count: number): number[] | null {
  const i = allIds.indexOf(fromId)
  if (i === -1 || count < 2 || i + count > allIds.length) return null
  return allIds.slice(i, i + count)
}

// line_alignment._join_source: Korean keeps one space between two Hangul
// characters (sentence punctuation after the first ignored); Chinese and Japanese join without.
const SENTENCE_PUNCT_END = /[.,!?;:\u3002\uff0e\uff0c\uff01\uff1f\u2026~]+$/
const isHangul = (ch: string) => (ch >= '\uac00' && ch <= '\ud7a3') || (ch >= '\u3131' && ch <= '\u318e')

function joinSource(first: string, second: string): string {
  const a = first.trimEnd()
  const b = second.trim()
  const last = a.replace(SENTENCE_PUNCT_END, '').slice(-1)
  return last && b && isHangul(last) && isHangul(b[0]) ? `${a} ${b}` : a + b
}

/** Joined text as the server's merge builds it (source joined as above, en space-joined). */
export function mergedText(lines: Pick<ReviewLine, 'zh' | 'en'>[]): { zh: string; en: string } {
  let zh = ''
  let en = ''
  lines.forEach((l, i) => {
    zh = i === 0 ? l.zh : joinSource(zh, l.zh)
    en = i === 0 ? l.en : (en.trimEnd() + ' ' + l.en.trim()).trim()
  })
  return { zh, en }
}

export const MAX_MERGE_LINES = 50

export const LINES_CHANGED_MESSAGE = 'Lines changed since this page loaded. Reload and try again.'
/** What the server gave back to undo one structural change (the snapshot taken before it, and
 *  a fingerprint of the lines it left, so an undo refuses if they were edited since). */
export interface UndoHandle {
  historyId: number
  fingerprint: string
}

export function undoHandleOf(r: { history_id?: number | null; lines_fingerprint?: string | null }): UndoHandle | null {
  return r.history_id && r.lines_fingerprint ? { historyId: r.history_id, fingerprint: r.lines_fingerprint } : null
}

// The words every Review message uses for the saved versions; a message with them gets a button that opens them.
export const LINE_HISTORY_WORDS = 'Records → Line history'
export const mentionsLineHistory = (text: string | null): boolean => !!text && text.includes(LINE_HISTORY_WORDS)

export const UNDO_CHANGED_MESSAGE = 'The lines changed since. Restore from Records → Line history instead.'
export const UNDO_GONE_MESSAGE = 'This change can no longer be undone here. Records → Line history has the saved versions.'
// Not "use Records instead": a Records restore would delete that note or tag without asking.
export const UNDO_NOTES_MESSAGE =
  'A note or emotion tag was added to a line this undo would remove, so nothing was changed. Restoring from Records would delete it: move or copy the note first.'

/** The Records restore warning: it removes those lines and deletes their notes and tags. */
export function restoreLossText(lines: number): string {
  return lines === 1
    ? '1 line this would remove has a note or emotion tag. Restoring deletes them. Move or copy the note first to keep it.'
    : `${lines} lines this would remove have notes or emotion tags. Restoring deletes them. Move or copy the notes first to keep them.`
}

export type UndoKind = 'split' | 'merge' | 'delete' | 'resplit'

/** What an undo really brings back: notes and emotion tags live outside the snapshot, so a
 *  deleted line's are gone and a merge's stay on the line they were merged into (except where
 *  that line had its own tag, or a note on the same term, which won). */
export function undoDoneMessage(kind: UndoKind): string {
  if (kind === 'delete')
    return 'Undone. The line is back with its text, translation, timing, speaker and flag, but not its notes or emotion tag.'
  if (kind === 'merge')
    return 'Undone. The merged lines are back. Their notes and emotion tags stay on the line they were merged into, unless that line already had its own tag or a note on the same word.'
  return 'Undone. The lines are back as they were before.'
}

/** A refused undo in plain text, and whether the offer is still worth keeping (a running job
 *  only delays it), or null to show the generic banner. */
export function undoRefusal(e: unknown): { text: string; keepOffer: boolean } | null {
  if (!(e instanceof ApiError)) return null
  if (e.status === 404) return { text: UNDO_GONE_MESSAGE, keepOffer: false }
  if (e.status !== 409) return null
  if ((e.details as { reason?: unknown } | undefined)?.reason === 'notes_on_removed_lines')
    return { text: UNDO_NOTES_MESSAGE, keepOffer: false }
  return /job/i.test(e.message) ? { text: JOB_RUNNING_MESSAGE, keepOffer: true } : { text: UNDO_CHANGED_MESSAGE, keepOffer: false }
}

/** A restore refused because a line it removes gained a note or emotion tag. */
export function notesAddedSince(e: unknown): boolean {
  return e instanceof ApiError && e.status === 409 &&
    (e.details as { reason?: unknown } | undefined)?.reason === 'notes_on_removed_lines'
}

/** Plain text for a structure-edit failure, or null to show the generic banner. */
export function structureErrorText(e: unknown): string | null {
  if (!(e instanceof ApiError) || e.status !== 409) return null
  return /job/i.test(e.message) ? JOB_RUNNING_MESSAGE : LINES_CHANGED_MESSAGE
}

// Mirrors the server's own refusal: only a live queued/running job on THIS
// title counts. A job left behind by a dead process (`stale`) is ignored, as is
// one whose id merely ends in the same number (a source or series job).
export function jobRunsOnDrama(
  jobs: JobLike<'job_id' | 'status' | 'drama_id' | 'stale'>[],
  dramaId: number,
): boolean {
  return jobs.some((j) => {
    if (j.status !== 'running' && j.status !== 'queued') return false
    if (j.stale) return false
    if (j.drama_id !== undefined) return j.drama_id === dramaId
    const cut = j.job_id.lastIndexOf('_')
    return cut !== -1 && j.job_id.slice(cut + 1) === String(dramaId)
  })
}

export function lineRange(lines: Pick<ReviewLine, 'idx'>[]): string {
  if (lines.length === 0) return ''
  const a = lineNumber(lines[0].idx)
  const b = lineNumber(lines[lines.length - 1].idx)
  return a === b ? `#${a}` : `#${a}–#${b}`
}

// Review's Jump to: what its ‹ › step through. A gap is a stretch of the audio with no line.
export type JumpKind = StepKind | 'gap'
export const JUMP_KINDS: JumpKind[] = ['flagged', 'unreviewed', 'no_speaker', 'gap']
const JUMP_NAME: Record<JumpKind, string> = { flagged: 'Flagged', unreviewed: 'Not checked', no_speaker: 'No speaker', gap: 'Gap' }
export const JUMP_ONE: Record<JumpKind, string> = { flagged: 'flagged line', unreviewed: 'line to check', no_speaker: 'line with no speaker', gap: 'gap' }
// The keys for previous / next, which the Shortcuts sheet also lists.
export const JUMP_KEYS: Record<JumpKind, [string, string]> = {
  flagged: ['Alt+↑', 'Alt+↓'], unreviewed: ['Shift+U', 'U'], no_speaker: ['Shift+N', 'N'], gap: ['Shift+G', 'G'],
}

/** A kind's visible text and its spoken label. Only kinds with something to step to are listed, so the count is above 0. */
export function jumpKindLabel(kind: JumpKind, count: number): { text: string; label: string } {
  return { text: `${JUMP_NAME[kind]} ${count}`, label: `${JUMP_NAME[kind]}, ${count}` }
}

/** The remembered kind while it has somewhere to go, else the first that has; the remembered one when none has. */
export function pickJumpKind(remembered: string, counts: Record<JumpKind, number>): JumpKind {
  const kind = (JUMP_KINDS as string[]).includes(remembered) ? (remembered as JumpKind) : 'flagged'
  if (counts[kind] > 0) return kind
  return JUMP_KINDS.find((k) => counts[k] > 0) ?? kind
}

// The phone's line bar has room for one step button; a gap has no line for it to open.
const STEP_KINDS: StepKind[] = ['flagged', 'unreviewed', 'no_speaker']
export const PHONE_STEP: Record<StepKind, { text: string; label: string }> = {
  flagged: { text: 'Next flagged\u00a0›', label: 'Next flagged line' },
  unreviewed: { text: 'Next unchecked\u00a0›', label: 'Next unchecked line' },
  no_speaker: { text: 'Next no speaker\u00a0›', label: 'Next line with no speaker' },
}

/** What that button steps to: Jump to's remembered kind while it has lines, else the first kind that has; null when none has. */
export function phoneStepKind(remembered: string, counts: Record<StepKind, number>): StepKind | null {
  const has = STEP_KINDS.filter((k) => counts[k] > 0)
  return has.find((k) => k === remembered) ?? has[0] ?? null
}

export function chipLabel(filter: LineFilter, count: number | null): string {
  const n = count === null ? '' : ` ${count}`
  if (filter === 'all') return `All${n}`
  if (filter === 'flagged') return `Flagged${n}`
  if (filter === 'unreviewed') return `Not checked${n}`
  if (filter === 'shaky') return `Unsure${n}`
  if (filter === 'risk') return `Need a look${n}`
  if (filter === 'marked') return `Marked${n}`
  return `Untranslated${n}`
}

// One line per count, so a reviewer can tell which number to work down: several sound alike.
const COUNT_HELP: Record<LineFilter, string> = {
  all: 'All: every line of the title.',
  flagged: 'Flagged: lines a check flagged, checked or not. The Review tab shows this number.',
  untranslated: 'Untranslated: lines with source text and no English yet.',
  unreviewed: 'Not checked: translated lines nobody has marked checked yet.',
  shaky: 'Unsure: unchecked lines Whisper was unsure of, least sure first.',
  risk: 'Need a look: unchecked lines with a flag, a mark, an unsure Whisper score or no speaker, riskiest first.',
  marked: 'Marked: lines marked wrong or mixed.',
}
const COVERAGE_HELP = 'Coverage notes: the number on Look for problems, what Coverage found (long lines, gaps, pacing, changed source). It counts findings, not lines.'

/** The counts' help, in chip order, for the chips shown; `coverage` adds the Look for problems tab's number. */
export const countsHelp = (shown: LineFilter[], coverage: boolean): string =>
  [...shown.map((f) => COUNT_HELP[f]), ...(coverage ? [COVERAGE_HELP] : [])].join('\n')

/** Has words but no speaker, and nobody cleared it on purpose or marked it a sound cue (review_lines_service.needs_speaker). */
export const needsSpeaker = (line: Pick<ReviewLine, 'speaker' | 'speaker_manual' | 'sfx' | 'zh' | 'en'>) =>
  !line.speaker && !line.speaker_manual && !line.sfx && !!(line.zh.trim() || line.en.trim())

/** Next/previous line still needing a speaker in search results after `fromIndex` (-1 = from the edge). */
export function nextNeedingSpeakerId(lines: ReviewLine[], fromIndex: number, delta: 1 | -1): number | null {
  const start = fromIndex === -1 ? (delta > 0 ? 0 : lines.length - 1) : fromIndex + delta
  for (let j = start; j >= 0 && j < lines.length; j += delta) if (needsSpeaker(lines[j])) return lines[j].id
  return null
}

/** A translated line nobody has marked checked (review_lines_service._is_unreviewed). */
const isUnreviewed = (line: Pick<ReviewLine, 'en' | 'reviewed'>) => !!line.en.trim() && !line.reviewed

/** Mirrors review_lines_service.SHAKY_BELOW: Whisper was unsure of the line and nobody has checked it since. */
const SHAKY_BELOW = 0.6
export const isShaky = (line: Pick<ReviewLine, 'confidence' | 'reviewed'>) =>
  line.confidence != null && line.confidence < SHAKY_BELOW && !line.reviewed

/** How strongly to tint an unchecked line the transcriber was unsure of: 'low' under 0.3, 'mid' under 0.6 (the Unsure badge), 'soft' under 0.8 (the Risk filter). */
export function unsureLevel(line: Pick<ReviewLine, 'confidence' | 'reviewed'>): 'low' | 'mid' | 'soft' | null {
  const c = line.confidence
  if (c == null || line.reviewed) return null
  return c < 0.3 ? 'low' : c < SHAKY_BELOW ? 'mid' : c < 0.8 ? 'soft' : null
}

/** Mirrors review_lines_service._risk_score > 0: any flag, a mark, or confidence under 0.8, on a translated unchecked line. */
export const RISK_CONFIDENCE_BELOW = 0.8
const isRisky = (line: Pick<ReviewLine, 'en' | 'reviewed' | 'flag' | 'confidence' | 'mark'>) =>
  isUnreviewed(line) && (!!line.flag || !!line.mark || (line.confidence != null && line.confidence < RISK_CONFIDENCE_BELOW))

/** Whether the server's filter (review_lines_service._visible) still lists this line. */
export function inFilter(line: ReviewLine, filter: LineFilter): boolean {
  if (filter === 'flagged') return !!line.flag
  if (filter === 'untranslated') return !!line.zh.trim() && !line.en.trim()
  if (filter === 'unreviewed') return isUnreviewed(line)
  if (filter === 'shaky') return isShaky(line)
  if (filter === 'risk') return isRisky(line)
  if (filter === 'marked') return !!line.mark
  return true
}

// sourceStage: the first stage's name as the title's kind shows it (stageLabel).
export function emptyMessage(filter: LineFilter, term: string, sourceStage: string): string {
  if (term) return `No lines match “${term}”.`
  if (filter === 'flagged') return 'No flagged lines. Nice.'
  if (filter === 'untranslated') return 'Every line has English.'
  if (filter === 'unreviewed') return 'Every translated line is checked.'
  if (filter === 'shaky') return 'No unchecked lines Whisper was unsure of.'
  if (filter === 'risk') return 'No unchecked line has a flag or low confidence.'
  if (filter === 'marked') return 'No lines marked wrong or mixed.'
  return `No lines yet. Add them on ${sourceStage} first.`
}

/** One line per speaker, e.g. "Anna  3:40 · 62% · 41 turns", biggest first. */
export function speakerTimeLines(s: SpeakerTimeSummary): string[] {
  return s.speakers.map((x) => `${x.label}  ${formatDuration(x.seconds)} · ${x.percent}% · ${x.turns} turn${x.turns === 1 ? '' : 's'}`)
}

/** Footer for the speaker time list: total speech and audio no turn covers. */
export function speakerTimeFooter(s: SpeakerTimeSummary): string {
  const gap = s.uncovered_seconds === null ? '' : `; ${formatDuration(s.uncovered_seconds)} of the audio has no speaker turn`
  return `${formatDuration(s.total_speech_seconds)} of speech in the saved detection${gap}.`
}

// Lines someone edited while the version switch ran keep their own English.
export function keptNote(n: number): string {
  if (n <= 0) return ''
  return n === 1 ? ' 1 line was edited meanwhile and kept.' : ` ${n} lines were edited meanwhile and kept.`
}


/** A stored timestamp as local date and time. The server writes UTC without a zone mark, so one is added before parsing. */
export function formatStamp(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(/(?:Z|[+-]\d{2}:?\d{2})$/.test(iso) ? iso : `${iso}Z`)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

// The number typed into a jump box, clamped to 1..max; null (keep the old value) for empty or non-numeric text.
export function parseJump(text: string, max: number): number | null {
  const t = text.trim()
  if (!/^\d+$/.test(t) || max < 1) return null
  return Math.min(Math.max(Number(t), 1), max)
}

/** Ctrl/Cmd+Z, not typed into a field (text fields keep their own undo) and not mid-IME. */
export function isUndoKey(e: { key: string; ctrlKey: boolean; metaKey: boolean; altKey: boolean; shiftKey: boolean; isComposing?: boolean; keyCode?: number }, inTextField: boolean): boolean {
  if (e.isComposing || e.keyCode === 229 || inTextField) return false
  return (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'z'
}

/** The name of one AI check's Bulk switch and help button; the same word on four rows is not a name. */
export const bulkControlName = (checkLabel: string) => `Bulk: ${checkLabel}`

/** The hidden live text after a split cut moves; the pieces' own full stops would double the one added here. */
export function splitAnnouncement(first: string, second: string): string {
  const bare = (t: string) => t.replace(/[.。]\s*$/, '')
  return `First piece: ${bare(first)}. Second piece: ${bare(second)}.`
}
