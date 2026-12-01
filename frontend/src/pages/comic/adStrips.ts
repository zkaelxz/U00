// Finds ad or publisher strips that repeat along the edges of a chapter's pages so the reader can trim them.
// A strip counts only if it is near-identical on most pages; story art never repeats that way.
import { useEffect, useState } from 'react'

import type { Crop } from './cropBounds'

export type Edge = 't' | 'b' | 'l' | 'r'
export type GraySample = { w: number; h: number; gray: Uint8ClampedArray }
export type StripTemplate = { w: number; h: number; edges: Partial<Record<Edge, Uint8Array[]>> }

const SAMPLE_WIDTH = 128
// Enough pages to tell a repeat from a coincidence, few enough that a long chapter is not downloaded whole.
const MIN_PAGES = 4
const MAX_TEMPLATE_PAGES = 12
const MATCH_SHARE = 0.6
// A running title or page number is thinner than this; a banner is not.
const MIN_DEPTH = 0.03
const MAX_DEPTH = 0.12
const TOLERANCE = 24
// Of one line's pixels; lets a changing page number inside a banner pass.
const LINE_PIXEL_SHARE = 0.93
const PAGE_LINE_SHARE = 0.9
// A flat strip is a margin, which crop borders already handles.
const MIN_SPREAD = 12
// Clear of a text box so a bubble's tail or outline is never clipped.
const BOX_PAD = 1

const EDGES: Edge[] = ['t', 'b', 'l', 'r']

const sizeOf = (s: { w: number; h: number }, e: Edge) => (e === 't' || e === 'b' ? s.h : s.w)

function lineAt(s: GraySample, e: Edge, k: number): Uint8Array {
  const { w, h, gray } = s
  if (e === 't' || e === 'b') {
    const y = e === 't' ? k : h - 1 - k
    return new Uint8Array(gray.subarray(y * w, y * w + w))
  }
  const x = e === 'l' ? k : w - 1 - k
  const out = new Uint8Array(h)
  for (let y = 0; y < h; y++) out[y] = gray[y * w + x]
  return out
}

function similar(a: Uint8Array, b: Uint8Array): boolean {
  let n = 0
  for (let i = 0; i < a.length; i++) if (Math.abs(a[i] - b[i]) <= TOLERANCE) n++
  return n / a.length >= LINE_PIXEL_SHARE
}

function median(lines: Uint8Array[]): Uint8Array {
  const out = new Uint8Array(lines[0].length)
  const col = new Array<number>(lines.length)
  for (let i = 0; i < out.length; i++) {
    for (let j = 0; j < lines.length; j++) col[j] = lines[j][i]
    col.sort((a, b) => a - b)
    out[i] = col[Math.floor(col.length / 2)]
  }
  return out
}

function spread(lines: Uint8Array[]): number {
  let sum = 0
  let sq = 0
  let n = 0
  for (const l of lines) for (const v of l) { sum += v; sq += v * v; n++ }
  const mean = sum / n
  return Math.sqrt(Math.max(0, sq / n - mean * mean))
}

/** The repeating strip on each edge of a chapter, from a spread of its pages; null when nothing repeats. */
export function buildTemplate(samples: GraySample[]): StripTemplate | null {
  const groups = new Map<string, GraySample[]>()
  for (const s of samples) {
    const key = `${s.w}x${s.h}`
    groups.set(key, [...(groups.get(key) ?? []), s])
  }
  const group = [...groups.values()].sort((a, b) => b.length - a.length)[0]
  if (!group || group.length < MIN_PAGES) return null
  const { w, h } = group[0]
  const edges: StripTemplate['edges'] = {}
  for (const e of EDGES) {
    const size = sizeOf(group[0], e)
    const limit = Math.floor(size * MAX_DEPTH)
    const run: Uint8Array[] = []
    for (let k = 0; k < limit; k++) {
      const lines = group.map((s) => lineAt(s, e, k))
      const mid = median(lines)
      if (lines.filter((l) => similar(l, mid)).length / lines.length < MATCH_SHARE) break
      run.push(mid)
    }
    if (run.length / size >= MIN_DEPTH && spread(run) >= MIN_SPREAD) edges[e] = run
  }
  return Object.keys(edges).length ? { w, h, edges } : null
}

/** The strips this page really carries, as fractions of the page; null when it carries none. */
export function matchPage(template: StripTemplate, s: GraySample): Crop | null {
  if (s.w !== template.w || s.h !== template.h) return null
  const crop: Crop = { l: 0, t: 0, r: 0, b: 0 }
  for (const e of EDGES) {
    const run = template.edges[e]
    if (!run) continue
    let n = 0
    for (let k = 0; k < run.length; k++) if (similar(lineAt(s, e, k), run[k])) n++
    if (n / run.length >= PAGE_LINE_SHARE) crop[e] = run.length / sizeOf(s, e)
  }
  return crop.l || crop.t || crop.r || crop.b ? crop : null
}

type Box = { left: number; top: number; width: number; height: number }

/** Drops a side whose strip a text box reaches into, so no bubble or lettering is ever trimmed. */
export function dropTouchedSides(crop: Crop, boxes: Box[]): Crop | null {
  const out = { ...crop }
  for (const b of boxes) {
    if (b.top < crop.t * 100 + BOX_PAD) out.t = 0
    if (b.top + b.height > 100 - crop.b * 100 - BOX_PAD) out.b = 0
    if (b.left < crop.l * 100 + BOX_PAD) out.l = 0
    if (b.left + b.width > 100 - crop.r * 100 - BOX_PAD) out.r = 0
  }
  return out.l || out.t || out.r || out.b ? out : null
}

/** One crop from two, taking the larger trim on each side. */
export function mergeCrops(a: Crop | null, b: Crop | null): Crop | null {
  if (!a || !b) return a ?? b
  return { l: Math.max(a.l, b.l), t: Math.max(a.t, b.t), r: Math.max(a.r, b.r), b: Math.max(a.b, b.b) }
}

/** The page pictures of each chapter's story pages, keyed by chapter id ('' when the title has none). */
export function storyPictures<P extends { hidden?: boolean; cover?: boolean; chapter_id?: string | null }>(pages: P[], srcFor: (p: P) => string): Map<string, string[]> {
  const by = new Map<string, string[]>()
  for (const p of pages) {
    if (p.hidden || p.cover) continue
    const key = p.chapter_id ?? ''
    by.set(key, [...(by.get(key) ?? []), srcFor(p)])
  }
  return by
}

export function adStripsFor(dramaId: number, p: { chapter_id?: string | null }, pictures: Map<string, string[]>) {
  const chapter = p.chapter_id ?? ''
  return { key: `${dramaId}:${chapter}`, srcs: pictures.get(chapter) ?? [] }
}

const samples = new Map<string, Promise<GraySample | null>>()

function loadGray(src: string): Promise<GraySample | null> {
  const known = samples.get(src)
  if (known) return known
  const p = new Promise<GraySample | null>((resolve) => {
    const img = new Image()
    img.onload = () => {
      try {
        const w = SAMPLE_WIDTH
        const h = Math.max(1, Math.round((img.naturalHeight * w) / img.naturalWidth))
        const canvas = document.createElement('canvas')
        canvas.width = w
        canvas.height = h
        const ctx = canvas.getContext('2d', { willReadFrequently: true })
        if (!ctx) return resolve(null)
        ctx.drawImage(img, 0, 0, w, h)
        const rgba = ctx.getImageData(0, 0, w, h).data
        const gray = new Uint8ClampedArray(w * h)
        for (let i = 0; i < gray.length; i++) gray[i] = (rgba[i * 4] * 77 + rgba[i * 4 + 1] * 150 + rgba[i * 4 + 2] * 29) >> 8
        resolve({ w, h, gray })
      } catch {
        // A picture the canvas may not read is shown whole.
        resolve(null)
      }
    }
    img.onerror = () => resolve(null)
    img.src = src
  })
  samples.set(src, p)
  return p
}

const templates = new Map<string, Promise<StripTemplate | null>>()

function templateFor(key: string, srcs: string[]): Promise<StripTemplate | null> {
  const known = templates.get(key)
  if (known) return known
  const step = Math.max(1, srcs.length / MAX_TEMPLATE_PAGES)
  const picked = Array.from({ length: Math.min(srcs.length, MAX_TEMPLATE_PAGES) }, (_, i) => srcs[Math.floor(i * step)])
  const p = Promise.all(picked.map(loadGray)).then((all) => buildTemplate(all.filter((s): s is GraySample => !!s)))
  templates.set(key, p)
  return p
}

/** The repeating strips on this page, while `enabled`; null until measured and for a page that carries none. */
export function useAdStrips(chapterKey: string, chapterSrcs: string[], src: string, enabled: boolean): Crop | null {
  const [found, setFound] = useState<{ key: string; src: string; crop: Crop | null } | null>(null)
  useEffect(() => {
    if (!enabled) return undefined
    let live = true
    void templateFor(chapterKey, chapterSrcs).then(async (t) => {
      const own = t ? await loadGray(src) : null
      if (live) setFound({ key: chapterKey, src, crop: t && own ? matchPage(t, own) : null })
    })
    return () => {
      live = false
    }
    // The picture list only decides the first build; a later change to it must not re-measure the chapter.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, chapterKey, src])
  return enabled && found && found.key === chapterKey && found.src === src ? found.crop : null
}
