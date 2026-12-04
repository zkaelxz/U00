/*
 * Which line the "Captions over video" overlay shows, and when. Pure so the
 * timing is testable; LiveCaptions.tsx only feeds it the clock.
 *
 * A cue's start is seconds on the session's own timeline. The picture plays
 * `delay` seconds behind live, so the caption is due `delay` after the speech,
 * not when the cue happens to reach this browser. The timeline's place on the
 * wall clock is estimated from the cue that arrived with the least lag.
 */
import type { LiveCue } from '../../types/live'

/** A caption stays at least this long, so a short word can be read. */
export const HOLD_MIN_S = 3
/** ...and is cleared after this long even when the speaker went on. */
export const HOLD_MAX_S = 8
/** A line stays up to this long when the next one is not due yet, so a long line is not cut mid-sentence. */
export const HOLD_UNTIL_NEXT_MAX_S = 15

/** A caption longer than this is shown in pieces: five lines filled the small floating window and pushed the first one off its top. */
export const CAPTION_PIECE_CHARS = 60

const SENTENCE_END = /[.!?。！？…]["'”’)）]*\s*/g
const CLAUSE_END = /[,;:、，；：]\s*/g

/** The last break (index just after it) in `text` matching `re`, at or past half of `text`, else -1. */
function lastBreak(text: string, re: RegExp): number {
  let at = -1
  for (const m of text.matchAll(re)) {
    const end = (m.index ?? 0) + m[0].length
    if (end >= text.length / 2) at = end
  }
  return at
}

/** `text` cut into pieces of at most `max` characters, at a sentence end if there is one, else a comma, else a space, else anywhere (Chinese and Japanese have no spaces). */
export function splitCaption(text: string, max = CAPTION_PIECE_CHARS): string[] {
  const out: string[] = []
  let rest = text.trim()
  while (rest.length > max) {
    // One past the limit, so a break right at the limit still counts.
    const window = rest.slice(0, max + 1)
    let cut = lastBreak(window, SENTENCE_END)
    if (cut < 0) cut = lastBreak(window, CLAUSE_END)
    if (cut < 0) cut = lastBreak(window, /\s+/g)
    if (cut < 0 || cut > max) cut = max
    out.push(rest.slice(0, cut).trim())
    rest = rest.slice(cut).trim()
  }
  if (rest) out.push(rest)
  return out
}

/** The piece of `text` to show `progress` (0 to 1) of the way through its time on screen; pieces take time in proportion to their length. */
export function pieceAt(text: string, progress: number): string {
  const pieces = splitCaption(text)
  if (pieces.length < 2) return text
  const total = pieces.reduce((n, piece) => n + piece.length, 0)
  const at = Math.min(Math.max(progress, 0), 0.999999) * total
  let seen = 0
  for (const piece of pieces) {
    seen += piece.length
    if (at < seen) return piece
  }
  return pieces[pieces.length - 1]
}

export interface Caption {
  id: number
  text: string
  /** True while only the transcript is known. */
  pending: boolean
}

/** Wall-clock ms at which the session timeline read 0, judged from when cues arrived. */
function timelineOrigin(cues: LiveCue[], arrivedAt: ReadonlyMap<number, number>): number | null {
  let origin: number | null = null
  for (const c of cues) {
    const at = arrivedAt.get(c.id)
    if (at === undefined) continue
    const o = at - c.start * 1000
    if (origin === null || o < origin) origin = o
  }
  return origin
}

/** A chunk's lines are paced over at most this much of their own timeline when they arrive late. */
const DEFAULT_REPLAY_SPAN_S = 20

/**
 * Wall-clock ms from which each cue may be shown when it arrived too late for its due
 * time: a chunk's lines all arrive at once, so with little picture delay they would
 * all be due together and only the last one drawn. They are paced from their arrival
 * as they were spoken instead, but only the lines of the batch's newest chunk (less than
 * `spanS` before its newest line): older ones, from a backlog or a reload that brings in
 * the whole feed, stay at the arrival so the newest chunk is not held back.
 */
function pacedStarts(cues: LiveCue[], arrivedAt: ReadonlyMap<number, number>, spanS: number): Map<number, number> {
  const last = new Map<number, number>()
  for (const c of cues) {
    const at = arrivedAt.get(c.id)
    if (at !== undefined) last.set(at, Math.max(last.get(at) ?? -Infinity, c.start))
  }
  // Only lines less than one chunk before the batch's newest can share its chunk; older
  // ones (an earlier chunk, or history) stay at the arrival and are replaced at once.
  const first = new Map<number, number>()
  const inChunk = (c: LiveCue, at: number) => c.start > (last.get(at) ?? 0) - Math.max(0, spanS)
  for (const c of cues) {
    const at = arrivedAt.get(c.id)
    if (at !== undefined && inChunk(c, at)) first.set(at, Math.min(first.get(at) ?? Infinity, c.start))
  }
  const out = new Map<number, number>()
  for (const c of cues) {
    const at = arrivedAt.get(c.id)
    if (at === undefined) continue
    out.set(c.id, inChunk(c, at) ? at + (c.start - (first.get(at) ?? c.start)) * 1000 : at)
  }
  return out
}

/** Wall-clock ms at which this cue's caption is due and when it clears. `pacedFrom`: see pacedStarts. */
function captionWindow(cue: LiveCue, origin: number, delayS: number, arrivedAt: number, pacedFrom = arrivedAt): [number, number] {
  // Never earlier than the cue's arrival: nothing can be shown before it is known.
  const from = Math.max(origin + (cue.start + delayS) * 1000, arrivedAt, pacedFrom)
  const hold = Math.min(HOLD_MAX_S, Math.max(HOLD_MIN_S, cue.end - cue.start + 1))
  return [from, from + hold * 1000]
}

/**
 * The chat messages to show now. Chat is read live while the picture plays `delayS` behind
 * it, so a message waits that long after this browser first saw it. Ids up to `baseline`
 * were already there when the panel opened (a reload), and are not held back.
 */
export function chatDue<T extends { id: number }>(
  messages: T[], seenAt: ReadonlyMap<number, number>, delayS: number, now: number, baseline = 0,
): T[] {
  const wait = Math.max(0, delayS) * 1000
  return messages.filter((m) => m.id <= baseline || (seenAt.get(m.id) ?? now) + wait <= now)
}

/** The caption to draw now: the newest cue that is due and not yet cleared. */
export function captionAt(
  cues: LiveCue[], arrivedAt: ReadonlyMap<number, number>, delayS: number, now: number, spanS = DEFAULT_REPLAY_SPAN_S,
): Caption | null {
  const origin = timelineOrigin(cues, arrivedAt)
  if (origin === null) return null
  const paced = pacedStarts(cues, arrivedAt, spanS)
  for (let i = cues.length - 1; i >= 0; i--) {
    const c = cues[i]
    const at = arrivedAt.get(c.id)
    if (at === undefined) continue
    const [from, ownUntil] = captionWindow(c, origin, Math.max(0, delayS), at, paced.get(c.id))
    // A newer cue that is due replaces this one, so only the newest due is tried.
    if (now < from) continue
    // With a next line coming, this one stays until it is due (up to a cap) rather than leaving a gap.
    const next = cues[i + 1]
    const nextAt = next && arrivedAt.get(next.id)
    const nextFrom = next && nextAt !== undefined
      ? captionWindow(next, origin, Math.max(0, delayS), nextAt, paced.get(next.id))[0] : null
    const until = nextFrom === null ? ownUntil : Math.max(ownUntil, Math.min(nextFrom, from + HOLD_UNTIL_NEXT_MAX_S * 1000))
    if (now >= until) return null
    const translated = c.translation === 'done' && c.translated.trim() !== ''
    const text = translated ? c.translated : c.text
    return { id: c.id, text: pieceAt(text, (now - from) / (until - from)), pending: c.translation === 'pending' }
  }
  return null
}

/** Whether the page's own full screen (picture and captions together) can be offered. */
export const canFullscreenWithCaptions = () => typeof document !== 'undefined' && document.fullscreenEnabled === true
