// Finds the blank margin around a scanned page so the reader can trim it. It works on a small copy of the page,
// so a long strip costs little; a page whose edges are not one flat colour is left whole.
import { useEffect, useState } from 'react'

export type Crop = { l: number; t: number; r: number; b: number }

const SAMPLE_WIDTH = 160
// Never trim more than this share from one side: a page that is mostly flat colour must not collapse.
const MAX_SIDE = 0.12
const TOLERANCE = 28
const BLANK_SHARE = 0.995
// A sliver of the margin stays so the art never touches the screen edge.
const KEEP = 0.004
const MIN_TRIM = 0.01

type Rgb = [number, number, number]

function colourAt(data: Uint8ClampedArray, w: number, x: number, y: number): Rgb {
  const i = (y * w + x) * 4
  return [data[i], data[i + 1], data[i + 2]]
}

const near = (a: Rgb, b: Rgb) => Math.max(Math.abs(a[0] - b[0]), Math.abs(a[1] - b[1]), Math.abs(a[2] - b[2])) <= TOLERANCE

/** The margin to trim as fractions of the page, or null when the page has no flat border to trim. */
export function cropFromPixels(data: Uint8ClampedArray, w: number, h: number): Crop | null {
  if (w < 8 || h < 8) return null
  const corners = [colourAt(data, w, 0, 0), colourAt(data, w, w - 1, 0), colourAt(data, w, 0, h - 1), colourAt(data, w, w - 1, h - 1)]
  const bg = corners[0]
  if (!corners.every((c) => near(c, bg))) return null
  const blankRow = (y: number) => {
    let n = 0
    for (let x = 0; x < w; x++) if (near(colourAt(data, w, x, y), bg)) n++
    return n / w >= BLANK_SHARE
  }
  const blankCol = (x: number) => {
    let n = 0
    for (let y = 0; y < h; y++) if (near(colourAt(data, w, x, y), bg)) n++
    return n / h >= BLANK_SHARE
  }
  const run = (size: number, blank: (i: number) => boolean, fromEnd: boolean) => {
    const limit = Math.floor(size * MAX_SIDE)
    let n = 0
    while (n < limit && blank(fromEnd ? size - 1 - n : n)) n++
    return Math.max(0, n / size - KEEP)
  }
  // A flat page (all one colour) has nothing to measure a margin against.
  let ink = 0
  for (let i = 0; i < w * h; i++) if (!near([data[i * 4], data[i * 4 + 1], data[i * 4 + 2]], bg)) ink++
  if (ink / (w * h) < 0.01) return null
  const crop = { l: run(w, blankCol, false), r: run(w, blankCol, true), t: run(h, blankRow, false), b: run(h, blankRow, true) }
  return Math.max(crop.l, crop.r, crop.t, crop.b) < MIN_TRIM ? null : crop
}

const cache = new Map<string, Crop | null>()

function measure(src: string): Promise<Crop | null> {
  return new Promise((resolve) => {
    const img = new Image()
    img.onload = () => {
      try {
        const scale = SAMPLE_WIDTH / img.naturalWidth
        const w = SAMPLE_WIDTH
        const h = Math.max(1, Math.round(img.naturalHeight * scale))
        const canvas = document.createElement('canvas')
        canvas.width = w
        canvas.height = h
        const ctx = canvas.getContext('2d', { willReadFrequently: true })
        if (!ctx) return resolve(null)
        ctx.drawImage(img, 0, 0, w, h)
        resolve(cropFromPixels(ctx.getImageData(0, 0, w, h).data, w, h))
      } catch {
        // A picture the canvas may not read is shown whole.
        resolve(null)
      }
    }
    img.onerror = () => resolve(null)
    img.src = src
  })
}

/** The page's margin to trim while `enabled`; null until measured, and for a page with nothing to trim. */
export function useCrop(src: string, enabled: boolean): Crop | null {
  const [found, setFound] = useState<{ src: string; crop: Crop | null } | null>(null)
  const cached = enabled ? cache.get(src) : undefined
  useEffect(() => {
    if (!enabled || cache.has(src)) return undefined
    let live = true
    void measure(src).then((crop) => {
      cache.set(src, crop)
      if (live) setFound({ src, crop })
    })
    return () => {
      live = false
    }
  }, [src, enabled])
  if (!enabled) return null
  if (cached !== undefined) return cached
  return found && found.src === src ? found.crop : null
}

/** A text box given in % of the whole page, moved into the trimmed page's own %. */
export function boxInCrop(box: { left: number; top: number; width: number; height: number }, crop: Crop) {
  const kx = 1 - crop.l - crop.r
  const ky = 1 - crop.t - crop.b
  return { left: (box.left - crop.l * 100) / kx, top: (box.top - crop.t * 100) / ky, width: box.width / kx, height: box.height / ky }
}
