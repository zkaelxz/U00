// Where a dragged box sits in a video's own picture, whatever bars the player draws around it.
import type { AreaBox } from '../../api/watchArea'

export interface Rect { left: number; top: number; width: number; height: number }

/** The part of a <video> element that shows the picture (object-fit: contain leaves bars on two sides). */
export function pictureRect(el: Rect, videoW: number, videoH: number): Rect {
  if (!videoW || !videoH || !el.width || !el.height) return el
  const scale = Math.min(el.width / videoW, el.height / videoH)
  const width = videoW * scale
  const height = videoH * scale
  return { left: el.left + (el.width - width) / 2, top: el.top + (el.height - height) / 2, width, height }
}

/** A drag from one point to another, as fractions of the picture, or null when it is too small or outside it. */
export function boxFromDrag(picture: Rect, a: { x: number; y: number }, b: { x: number; y: number }): AreaBox | null {
  const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v))
  const x1 = clamp(Math.min(a.x, b.x), picture.left, picture.left + picture.width)
  const x2 = clamp(Math.max(a.x, b.x), picture.left, picture.left + picture.width)
  const y1 = clamp(Math.min(a.y, b.y), picture.top, picture.top + picture.height)
  const y2 = clamp(Math.max(a.y, b.y), picture.top, picture.top + picture.height)
  const box = { x: (x1 - picture.left) / picture.width, y: (y1 - picture.top) / picture.height,
    w: (x2 - x1) / picture.width, h: (y2 - y1) / picture.height }
  return box.w < 0.02 || box.h < 0.02 ? null : box
}

const GAP = 8
/** The bottom of the picture is where subtitles and the player's controls sit. */
const KEEP_CLEAR_BOTTOM = 0.22

/**
 * Where a panel of `size` goes beside `box` (both in screen pixels), inside the picture and clear of its bottom
 * strip: right of the box, else left, above, below; when none fits (a phone), the top of the picture's free part.
 */
export function placePanel(picture: Rect, box: Rect, size: { width: number; height: number }): { left: number; top: number } {
  const right = picture.left + picture.width
  const bottom = picture.top + picture.height * (1 - KEEP_CLEAR_BOTTOM)
  const fit = (left: number, top: number) => left >= picture.left && top >= picture.top && left + size.width <= right && top + size.height <= bottom
  const topAligned = Math.max(picture.top, Math.min(box.top, bottom - size.height))
  const leftAligned = Math.max(picture.left, Math.min(box.left, right - size.width))
  const candidates = [
    { left: box.left + box.width + GAP, top: topAligned },
    { left: box.left - GAP - size.width, top: topAligned },
    { left: leftAligned, top: box.top - GAP - size.height },
    { left: leftAligned, top: box.top + box.height + GAP },
  ]
  return candidates.find((c) => fit(c.left, c.top))
    ?? { left: Math.max(picture.left, Math.min(leftAligned, right - size.width)), top: picture.top + GAP }
}
