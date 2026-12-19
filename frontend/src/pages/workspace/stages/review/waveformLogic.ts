// Pure helpers for the Review waveform timeline: the visible window, time <->
// pixel mapping, peak columns, and where a line's edges may be dragged to.

import type { LineWord, ReviewLine } from '../../../../types/review'

type Timed = Pick<ReviewLine, 'id' | 'idx' | 'start' | 'end'>

export interface View {
  start: number
  span: number
}

// A line shorter than this is unreadable on the timeline and nearly unplayable.
export const MIN_LINE_SECONDS = 0.1
export const MIN_SPAN = 2
export const MAX_SPAN = 120
export const DEFAULT_SPAN = 20
export const NUDGE_SECONDS = 0.05

// Round to the millisecond so a drag sends a clean number, not 12.340000001.
export const round3 = (s: number) => Math.round(s * 1000) / 1000

export function clampSpan(span: number): number {
  return Math.min(MAX_SPAN, Math.max(MIN_SPAN, span))
}

// The window shown for `span` seconds centred on `center`, kept inside the media.
export function viewAround(center: number, span: number, duration: number): View {
  const s = clampSpan(span)
  let start = center - s / 2
  if (Number.isFinite(duration) && duration > s) start = Math.min(start, duration - s)
  return { start: round3(Math.max(0, start)), span: s }
}

export function viewForLine(line: Pick<ReviewLine, 'start' | 'end'>, span: number, duration: number): View {
  // A long line must fit with a margin; a short one is shown in the default window.
  return viewAround((line.start + line.end) / 2, Math.max(span, (line.end - line.start) * 1.5), duration)
}

// Zoom about the middle of the window (factor < 1 zooms in).
export function zoomView(view: View, factor: number, duration: number): View {
  return viewAround(view.start + view.span / 2, view.span * factor, duration)
}

export function panView(view: View, seconds: number, duration: number): View {
  return viewAround(view.start + view.span / 2 + seconds, view.span, duration)
}

export const timeToX = (t: number, view: View, width: number) => ((t - view.start) / view.span) * width
export const xToTime = (x: number, view: View, width: number) => view.start + (x / width) * view.span

// Peaks (0-255) -> one 0..1 height per pixel column, the loudest bucket in each.
export function peakColumns(peaks: number[], columns: number): number[] {
  const out = new Array<number>(Math.max(0, columns)).fill(0)
  if (peaks.length === 0) return out
  for (let x = 0; x < columns; x += 1) {
    const lo = Math.floor((x * peaks.length) / columns)
    const hi = Math.max(lo + 1, Math.floor(((x + 1) * peaks.length) / columns))
    let m = 0
    for (let i = lo; i < hi && i < peaks.length; i += 1) m = Math.max(m, peaks[i])
    out[x] = m / 255
  }
  return out
}

// Buckets to request: about one per two pixels, within the server's 16..2000.
export function bucketsFor(width: number): number {
  return Math.min(2000, Math.max(16, Math.round(width / 2)))
}

export function visibleLines<T extends Pick<ReviewLine, 'start' | 'end'>>(lines: T[], view: View): T[] {
  return lines.filter((l) => l.end > view.start && l.start < view.start + view.span)
}

export interface EdgeBounds {
  // The earliest and latest the edge may sit.
  min: number
  max: number
}

// Where each edge of `line` may go. A neighbour that isn't on screen (another
// page, a filter, a search) makes the side facing it locked: the line could
// otherwise be dragged over a line we can't see. That includes the end of the
// last line of the title unless lineCount (every line in the title, not just
// this page) says it is the last: then nothing follows it, so its end may run
// to the end of the media.
export function edgeBounds(
  lines: Timed[], line: Timed, lineCount: number | null = null, mediaSeconds = NaN,
): { start: EdgeBounds; end: EdgeBounds } {
  const prev = lines.find((l) => l.idx === line.idx - 1)
  const next = lines.find((l) => l.idx === line.idx + 1)
  const floor = line.idx === 0 ? 0 : prev ? prev.end : line.start
  const isLast = lineCount !== null && line.idx === lineCount - 1
  const ceil = next ? next.start : isLast && Number.isFinite(mediaSeconds) ? mediaSeconds : line.end
  return {
    start: { min: Math.min(floor, line.start), max: Math.max(line.start, line.end - MIN_LINE_SECONDS) },
    end: { min: Math.min(line.end, line.start + MIN_LINE_SECONDS), max: Math.max(ceil, line.end) },
  }
}

export function clampEdge(proposed: number, bounds: EdgeBounds): number {
  return round3(Math.min(bounds.max, Math.max(bounds.min, proposed)))
}

// An edge dragged within this many pixels of a shot change lands on it.
export const SNAP_PX = 8

// The cut nearest `t` when it is within SNAP_PX on screen, else `t` unchanged.
export function snapToCut(t: number, cuts: number[], view: View, width: number): number {
  if (width <= 0 || cuts.length === 0) return t
  const reach = (SNAP_PX / width) * view.span
  let best = t
  let bestGap = reach
  for (const c of cuts) {
    const gap = Math.abs(c - t)
    if (gap <= bestGap) {
      best = c
      bestGap = gap
    }
  }
  return best
}

// The cut just after (dir 1) or before (dir -1) `t`; null at the ends. A cut
// within a frame of `t` counts as "here", so repeated presses keep moving.
export function neighbourCut(cuts: number[], t: number, dir: 1 | -1): number | null {
  const eps = 0.02
  const found = dir === 1 ? cuts.find((c) => c > t + eps) : [...cuts].reverse().find((c) => c < t - eps)
  return found ?? null
}

// `cuts` plus `found`, ascending and without repeats, so a pan keeps the cuts already found.
export function mergeCuts(cuts: number[], found: number[]): number[] {
  return [...new Set([...cuts, ...found])].sort((a, b) => a - b)
}

type WordTime = Pick<LineWord, 'start' | 'end'>

// The word being spoken at `t`, or -1 between and outside the words.
export function wordAt(words: WordTime[], t: number): number {
  return words.findIndex((w) => t >= w.start && t < w.end)
}

// Where an edge dragged to `t` lands: a shot change or a word edge within
// SNAP_PX, unless the drag holds Alt (free) for a point between them.
export function snapEdge(t: number, cuts: number[], words: WordTime[], view: View, width: number, free: boolean): number {
  if (free) return t
  return snapToCut(t, [...cuts, ...words.flatMap((w) => [w.start, w.end])], view, width)
}

// The word "Split at word" cuts before: the one whose start is nearest `t`.
// Never the first word, which would leave the first piece empty; null with
// fewer than two words.
export function nearestWordCut(words: WordTime[], t: number): number | null {
  let best: number | null = null
  let bestGap = Infinity
  for (let k = 1; k < words.length; k += 1) {
    const gap = Math.abs(words[k].start - t)
    if (gap < bestGap) {
      best = k
      bestGap = gap
    }
  }
  return best
}
