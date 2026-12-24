// The box that cuts a person's reference picture out of a comic page, in page pixels.
import { clampBox, moveBox, resizeBox, type Box, type PageSize } from '../../comic/editorGeometry'

// The server refuses a smaller one (comic/cast_pictures.py): there is nothing to recognise someone by.
const MIN_SIDE = 32

/** The same box with `at` as its middle, as far as the page's edges allow. */
export function centredBox(b: Box, at: { x: number; y: number }, page: PageSize): Box {
  return clampBox({ ...b, x: at.x - b.w / 2, y: at.y - b.h / 2 }, page)
}

/** Where the box starts: a square, high enough to be in view whole, since a page taller than the dialog opens at its top. */
export function firstBox(page: PageSize): Box {
  const side = Math.min(page.width, page.height) * 0.35
  return centredBox({ x: 0, y: 0, w: side, h: side }, { x: page.width / 2, y: Math.min(page.height / 2, page.width * 0.3) }, page)
}

const ARROWS: Record<string, [number, number]> = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }

/** An arrow key moves the box and Shift with one sizes it; null for any other key, which is left to the browser. */
export function boxAfterKey(b: Box, key: string, shift: boolean, page: PageSize): Box | null {
  const way = ARROWS[key]
  if (!way) return null
  const step = Math.max(1, Math.round(Math.min(page.width, page.height) / 50))
  const [dx, dy] = [way[0] * step, way[1] * step]
  return shift ? resizeBox(b, 'se', dx, dy, page) : moveBox(b, dx, dy, page)
}

/** What the box still needs before it can be used, or null. */
export const boxProblem = (b: Box): string | null =>
  b.w < MIN_SIDE || b.h < MIN_SIDE ? `a bigger box, at least ${MIN_SIDE} page pixels a side.` : null
