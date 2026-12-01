// Finds ad or publisher strips that repeat along the edges of a chapter's pages so the reader can trim them.
// A strip counts only if the same marks sit in the same place on several pages; story art never repeats that way.
import { useEffect, useState } from 'react'

import type { Crop } from './cropBounds'

export type Edge = 't' | 'b' | 'l' | 'r'
export type GraySample = { w: number; h: number; gray: Uint8ClampedArray }

const SAMPLE_WIDTH = 256
// Blocks are compared, not whole lines: a banner is often a logo covering only part of the width.
const BLOCK = 8
const MAX_DEPTH = 0.12
// A strip thinner than this is a running title or page number, not an ad.
const MIN_DEPTH = 0.03
// Flat blocks (blank margin, solid black) match everywhere and say nothing.
const MIN_STRUCTURE = 25
const BLOCK_TOLERANCE = 14
// Enough pages to tell a repeat from a coincidence, few enough that a long chapter is not downloaded whole.
const MIN_PAGES = 4
const MAX_TEMPLATE_PAGES = 12
// A repeating header may sit on a minority of pages, so only a fifth of them is asked for.
const MIN_RECURRENCE = 0.2
const MIN_BLOCKS = 6
// The template must be carried this closely by MIN_PAGES pages to count; a page then needs only TRIM_SHARE.
const CARRIER_SHARE = 0.85
const TRIM_SHARE = 0.7
const INK = 200
// A strip ends where the page is blank for this many lines; art that runs on without a gap is not separable from it.
const GAP_LINES = 1
// Clear of a text box so a bubble's tail or outline is never clipped.
const BOX_PAD = 1

const EDGES: Edge[] = ['t', 'b', 'l', 'r']

// Lines run from the edge inward; positions run along it.
const lengthOf = (s: { w: number; h: number }, e: Edge) => (e === 't' || e === 'b' ? s.w : s.h)
const depthOf = (s: { w: number; h: number }, e: Edge) => (e === 't' || e === 'b' ? s.h : s.w)

function px(s: GraySample, e: Edge, line: number, pos: number): number {
  switch (e) {
    case 't': return s.gray[line * s.w + pos]
    case 'b': return s.gray[(s.h - 1 - line) * s.w + pos]
    case 'l': return s.gray[pos * s.w + line]
    default: return s.gray[pos * s.w + (s.w - 1 - line)]
  }
}

function block(s: GraySample, e: Edge, i: number, j: number): Uint8Array {
  const out = new Uint8Array(BLOCK * BLOCK)
  for (let a = 0; a < BLOCK; a++) for (let b = 0; b < BLOCK; b++) out[a * BLOCK + b] = px(s, e, i * BLOCK + a, j * BLOCK + b)
  return out
}

function structure(v: Uint8Array): number {
  let sum = 0
  let sq = 0
  for (const x of v) { sum += x; sq += x * x }
  const mean = sum / v.length
  return Math.sqrt(Math.max(0, sq / v.length - mean * mean))
}

function close(a: Uint8Array, b: Uint8Array): boolean {
  let d = 0
  for (let i = 0; i < a.length; i++) d += Math.abs(a[i] - b[i])
  return d / a.length <= BLOCK_TOLERANCE
}

type StripBlock = { i: number; j: number; v: Uint8Array }
export type EdgeStrip = { depth: number; blocks: StripBlock[] }
export type StripTemplate = { w: number; h: number; edges: Partial<Record<Edge, EdgeStrip>> }

const shareOn = (strip: EdgeStrip, s: GraySample, e: Edge) =>
  strip.blocks.filter((b) => close(block(s, e, b.i, b.j), b.v)).length / strip.blocks.length

function findEdge(group: GraySample[], e: Edge): EdgeStrip | null {
  const first = group[0]
  const rows = Math.floor((depthOf(first, e) * MAX_DEPTH) / BLOCK)
  const cols = Math.floor(lengthOf(first, e) / BLOCK)
  const corner = Math.floor(lengthOf(first, e) * MAX_DEPTH)
  const need = Math.max(MIN_PAGES, Math.ceil(group.length * MIN_RECURRENCE))
  const all = group.map((s) => Array.from({ length: rows }, (_, i) => Array.from({ length: cols }, (_, j) => block(s, e, i, j))))
  let best: StripBlock[] = []
  for (let r = 0; r < group.length; r++) {
    const rec: StripBlock[] = []
    for (let i = 0; i < rows; i++) {
      for (let j = 0; j < cols; j++) {
        // The corners belong to the strips on the neighbouring edges (a side spine would otherwise run through this one).
        if (j * BLOCK < corner || (j + 1) * BLOCK > lengthOf(first, e) - corner) continue
        const v = all[r][i][j]
        if (structure(v) < MIN_STRUCTURE) continue
        if (all.filter((p) => close(p[i][j], v)).length >= need) rec.push({ i, j, v })
      }
    }
    if (rec.length > best.length) best = rec
  }
  if (best.length < MIN_BLOCKS) return null
  // Where the template has ink, line by line; the strip ends at the first blank gap so art past it is never taken.
  const ink = new Array<boolean>(rows * BLOCK).fill(false)
  for (const b of best) for (let k = 0; k < BLOCK * BLOCK; k++) if (b.v[k] < INK) ink[b.i * BLOCK + Math.floor(k / BLOCK)] = true
  const start = ink.indexOf(true)
  if (start < 0 || start > BLOCK * 2) return null
  let end = -1
  for (let k = start; k + GAP_LINES <= ink.length; k++) {
    if (!ink.slice(k, k + GAP_LINES).some(Boolean)) { end = k; break }
  }
  if (end < 0 || end / depthOf(first, e) < MIN_DEPTH) return null
  const strip: EdgeStrip = { depth: end, blocks: best.filter((b) => b.i * BLOCK < end) }
  const carriers = group.filter((s) => shareOn(strip, s, e) >= CARRIER_SHARE).length
  return strip.blocks.length >= MIN_BLOCKS && carriers >= MIN_PAGES ? strip : null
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
  const edges: StripTemplate['edges'] = {}
  for (const e of EDGES) {
    const strip = findEdge(group, e)
    if (strip) edges[e] = strip
  }
  return Object.keys(edges).length ? { w: group[0].w, h: group[0].h, edges } : null
}

/** The strips this page really carries, as fractions of the page; null when it carries none. */
export function matchPage(template: StripTemplate, s: GraySample): Crop | null {
  if (s.w !== template.w || s.h !== template.h) return null
  const crop: Crop = { l: 0, t: 0, r: 0, b: 0 }
  for (const e of EDGES) {
    const strip = template.edges[e]
    if (strip && shareOn(strip, s, e) >= TRIM_SHARE) crop[e] = strip.depth / depthOf(s, e)
  }
  return crop.l || crop.t || crop.r || crop.b ? crop : null
}

// A title strip or ad printed along one edge of a single page: wide, thin, and parted from the art by a blank line.
const BAND_MAX_DEPTH = 0.08
const BAND_START = 0.03
const BAND_LENGTH = 0.6
const BAND_ROW_INK = 0.02

function bandOn(s: GraySample, e: Edge): number {
  const along = lengthOf(s, e)
  const depth = depthOf(s, e)
  const limit = Math.floor(depth * BAND_MAX_DEPTH)
  const inked = new Uint8Array(along)
  let start = -1
  for (let line = 0; line < limit; line++) {
    let n = 0
    for (let pos = 0; pos < along; pos++) {
      if (px(s, e, line, pos) < INK) { n++; inked[pos] = 1 }
    }
    const row = n / along >= BAND_ROW_INK
    if (row && start < 0) start = line
    if (!row && start >= 0) {
      const covered = inked.reduce((a, v) => a + v, 0) / along
      return start <= depth * BAND_START && line / depth >= MIN_DEPTH && covered >= BAND_LENGTH ? line / depth : 0
    }
  }
  return 0
}

/** Wide bands along the edges of this page alone, as fractions of the page; null when no edge is such a band. */
export function edgeBands(s: GraySample): Crop | null {
  const crop: Crop = { l: bandOn(s, 'l'), t: bandOn(s, 't'), r: bandOn(s, 'r'), b: bandOn(s, 'b') }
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
  return { key: `${dramaId}:${chapter}`, srcs: pictures.get(chapter) ?? [], series: String(dramaId) }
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

const STORE_PREFIX = 'comic.adStrips.'

const toBase64 = (v: Uint8Array) => btoa(String.fromCharCode(...v))
const fromBase64 = (s: string) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0))

function saveSeries(series: string, t: StripTemplate) {
  const edges = Object.fromEntries(Object.entries(t.edges).map(([e, s]) => [e, { depth: s.depth, blocks: s.blocks.map((b) => ({ i: b.i, j: b.j, v: toBase64(b.v) })) }]))
  try {
    localStorage.setItem(STORE_PREFIX + series, JSON.stringify({ w: t.w, h: t.h, edges }))
  } catch {
    // Storage may be full or blocked; the chapter still trims from what it found itself.
  }
}

/** The strips remembered for a title, or null when none are kept or the saved copy is not one we wrote. */
function loadSeries(series: string): StripTemplate | null {
  try {
    const raw = JSON.parse(localStorage.getItem(STORE_PREFIX + series) ?? 'null') as { w: number; h: number; edges: Record<string, { depth: number; blocks: { i: number; j: number; v: string }[] }> } | null
    if (!raw || !Number.isInteger(raw.w) || !Number.isInteger(raw.h)) return null
    const edges: StripTemplate['edges'] = {}
    for (const e of EDGES) {
      const s = raw.edges?.[e]
      if (!s || !(s.depth > 0) || !Array.isArray(s.blocks)) continue
      const blocks = s.blocks.map((b) => ({ i: b.i, j: b.j, v: fromBase64(b.v) }))
      if (blocks.length >= MIN_BLOCKS && blocks.every((b) => Number.isInteger(b.i) && Number.isInteger(b.j) && b.v.length === BLOCK * BLOCK)) edges[e] = { depth: s.depth, blocks }
    }
    return Object.keys(edges).length ? { w: raw.w, h: raw.h, edges } : null
  } catch {
    return null
  }
}

// A short chapter may carry too few pages to find a strip on its own, so what the title's other chapters showed fills in.
export function withSeries(found: StripTemplate | null, series: string): StripTemplate | null {
  const kept = loadSeries(series)
  if (!found) return kept
  const merged = kept && kept.w === found.w && kept.h === found.h ? { ...found, edges: { ...kept.edges, ...found.edges } } : found
  saveSeries(series, merged)
  return merged
}

const templates = new Map<string, Promise<StripTemplate | null>>()

function templateFor(key: string, srcs: string[], series: string): Promise<StripTemplate | null> {
  const known = templates.get(key)
  if (known) return known
  const step = Math.max(1, srcs.length / MAX_TEMPLATE_PAGES)
  const picked = Array.from({ length: Math.min(srcs.length, MAX_TEMPLATE_PAGES) }, (_, i) => srcs[Math.floor(i * step)])
  const p = Promise.all(picked.map(loadGray)).then((all) => withSeries(buildTemplate(all.filter((s): s is GraySample => !!s)), series))
  templates.set(key, p)
  return p
}

/** The repeating strips on this page, while `enabled`; null until measured and for a page that carries none. */
export function useAdStrips(chapterKey: string, chapterSrcs: string[], series: string, src: string, enabled: boolean): Crop | null {
  const [found, setFound] = useState<{ key: string; src: string; crop: Crop | null } | null>(null)
  useEffect(() => {
    if (!enabled) return undefined
    let live = true
    void templateFor(chapterKey, chapterSrcs, series).then(async (t) => {
      const own = await loadGray(src)
      if (live) setFound({ key: chapterKey, src, crop: own ? mergeCrops(t ? matchPage(t, own) : null, edgeBands(own)) : null })
    })
    return () => {
      live = false
    }
    // The picture list only decides the first build; a later change to it must not re-measure the chapter.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, chapterKey, src])
  return enabled && found && found.key === chapterKey && found.src === src ? found.crop : null
}
