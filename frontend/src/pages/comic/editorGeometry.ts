// Pure geometry for the comic editor: boxes are in page pixels, the screen
// only enters through one scale (displayed width / page width).

export interface Box {
  x: number
  y: number
  w: number
  h: number
}
export interface PageSize {
  width: number
  height: number
}
export type Corner = 'nw' | 'ne' | 'sw' | 'se'

// The backend refuses a box under 1 px; a few more keeps a handle grabbable.
export const MIN_BOX = 8

const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), hi)

export function screenToPage(delta: number, scale: number): number {
  return scale > 0 ? delta / scale : 0
}
export function pageToScreen(value: number, scale: number): number {
  return value * scale
}

/** Whole pixels, as the server stores them, with the box kept inside the page. */
export function clampBox(b: Box, page: PageSize): Box {
  const w = clamp(Math.round(b.w), Math.min(MIN_BOX, page.width), page.width)
  const h = clamp(Math.round(b.h), Math.min(MIN_BOX, page.height), page.height)
  return { x: clamp(Math.round(b.x), 0, page.width - w), y: clamp(Math.round(b.y), 0, page.height - h), w, h }
}

export function moveBox(b: Box, dx: number, dy: number, page: PageSize): Box {
  return clampBox({ ...b, x: b.x + dx, y: b.y + dy }, page)
}

/** The corner follows the pointer; the opposite corner stays put. */
export function resizeBox(b: Box, corner: Corner, dx: number, dy: number, page: PageSize): Box {
  const minW = Math.min(MIN_BOX, page.width)
  const minH = Math.min(MIN_BOX, page.height)
  let left = b.x
  let top = b.y
  let right = b.x + b.w
  let bottom = b.y + b.h
  if (corner === 'nw' || corner === 'sw') left = clamp(left + dx, 0, right - minW)
  else right = clamp(right + dx, left + minW, page.width)
  if (corner === 'nw' || corner === 'ne') top = clamp(top + dy, 0, bottom - minH)
  else bottom = clamp(bottom + dy, top + minH, page.height)
  return clampBox({ x: left, y: top, w: right - left, h: bottom - top }, page)
}

export function sameBox(a: Box, b: Box): boolean {
  return a.x === b.x && a.y === b.y && a.w === b.w && a.h === b.h
}

/** The rectangle a drag from one page point to another draws, or null when it is too small to mean a box. */
export function drawnBox(a: { x: number; y: number }, b: { x: number; y: number }, page: PageSize): Box | null {
  // Clamping the points first keeps a drag that leaves the page a rectangle on the page edge.
  const x1 = clamp(Math.min(a.x, b.x), 0, page.width)
  const y1 = clamp(Math.min(a.y, b.y), 0, page.height)
  const x2 = clamp(Math.max(a.x, b.x), 0, page.width)
  const y2 = clamp(Math.max(a.y, b.y), 0, page.height)
  // A click or a jitter must not leave a box nobody can grab.
  if (x2 - x1 < MIN_BOX || y2 - y1 < MIN_BOX) return null
  return clampBox({ x: x1, y: y1, w: x2 - x1, h: y2 - y1 }, page)
}

/** Most points one brushed stroke may send (the server's limit). */
export const MAX_STROKE_POINTS = 400

/** Page-pixel points of a stroke, rounded, with the repeats dropped and at most `max` kept (first and last included). */
export function strokePoints(points: { x: number; y: number }[], max = MAX_STROKE_POINTS): number[][] {
  const rounded: number[][] = []
  for (const p of points) {
    const q = [Math.round(p.x), Math.round(p.y)]
    const last = rounded[rounded.length - 1]
    if (!last || last[0] !== q[0] || last[1] !== q[1]) rounded.push(q)
  }
  if (rounded.length <= max) return rounded
  const step = (rounded.length - 1) / (max - 1)
  return Array.from({ length: max }, (_, i) => rounded[Math.round(i * step)])
}
