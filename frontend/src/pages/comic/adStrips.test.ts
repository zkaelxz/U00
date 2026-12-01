import { beforeEach, describe, expect, it, vi } from 'vitest'

import { buildTemplate, dropTouchedSides, matchPage, mergeCrops, edgeBands, withSeries, type GraySample } from './adStrips'

const W = 256
const H = 400
// Story art starts here; above it is the page margin.
const ART_TOP = 40

// A page of white margin over seeded noise standing in for art; `logo` rows [from, to) get the same logo block on every page.
function page(seed: number, logo?: { from: number; to: number }): GraySample {
  const gray = new Uint8ClampedArray(W * H).fill(255)
  let s = seed * 9301 + 49297
  for (let y = ART_TOP; y < H; y++) {
    for (let x = 0; x < W; x++) {
      s = (s * 9301 + 49297) % 233280
      gray[y * W + x] = 60 + (s % 140)
    }
  }
  if (logo) {
    for (let y = logo.from; y < logo.to; y++) for (let x = 10; x < 110; x++) gray[y * W + x] = ((x >> 2) + (y >> 2)) % 2 ? 20 : 235
  }
  return { w: W, h: H, gray }
}

const LOGO = { from: 6, to: 25 }
// `n` pages, the first `withLogo` of which carry the logo.
const chapter = (n: number, withLogo: number, logo = LOGO) => Array.from({ length: n }, (_, i) => page(i + 1, i < withLogo ? logo : undefined))

describe('buildTemplate', () => {
  it('finds a header that sits on only some of the pages', () => {
    const t = buildTemplate(chapter(12, 5))!
    expect(t.edges.t?.depth).toBe(25)
    expect(t.edges.b).toBeUndefined()
  })

  it('finds nothing when no strip repeats', () => {
    expect(buildTemplate(chapter(12, 0))).toBeNull()
  })

  it('needs several pages to carry it', () => {
    expect(buildTemplate(chapter(12, 3))).toBeNull()
  })

  it('needs enough pages to compare at all', () => {
    expect(buildTemplate(chapter(3, 3))).toBeNull()
  })

  it('ignores a strip thinner than a running title', () => {
    expect(buildTemplate(chapter(12, 6, { from: 6, to: 10 }))).toBeNull()
  })

  it('leaves alone a strip that runs straight into the art', () => {
    expect(buildTemplate(chapter(12, 6, { from: 6, to: ART_TOP + 12 }))).toBeNull()
  })
})

describe('matchPage', () => {
  const t = buildTemplate(chapter(12, 5))!

  it('gives the share of the page the header covers', () => {
    expect(matchPage(t, page(99, LOGO))).toEqual({ l: 0, t: 25 / H, r: 0, b: 0 })
  })

  it('leaves a page without the header whole', () => {
    expect(matchPage(t, page(99))).toBeNull()
  })

  it('leaves a page of another size whole', () => {
    expect(matchPage(t, { ...page(99, LOGO), h: H + 1 })).toBeNull()
  })
})

// A page with a wide band of marks from row `from` to `to` over blank margin, then art.
const banded = (from: number, to: number, cols = 230) => {
  const p = page(7)
  for (let y = from; y < to; y++) for (let x = 10; x < 10 + cols; x++) p.gray[y * W + x] = ((x >> 2) + (y >> 2)) % 2 ? 20 : 235
  return p
}

describe('edgeBands', () => {
  it('finds a wide title strip parted from the art by a blank line', () => {
    expect(edgeBands(banded(6, 25))).toEqual({ l: 0, t: 25 / H, r: 0, b: 0 })
  })

  it('finds a band along a side edge too', () => {
    const p = page(7)
    for (let y = 0; y < H; y++) {
      for (let x = W - 24; x < W; x++) p.gray[y * W + x] = x >= W - 16 && x < W - 4 ? (((x >> 2) + (y >> 2)) % 2 ? 20 : 235) : 255
    }
    expect(edgeBands(p)?.r).toBeCloseTo(16 / W, 3)
  })

  it('leaves a narrow logo to the repeat rule', () => {
    expect(edgeBands(banded(6, 25, 60))).toBeNull()
  })

  it('leaves a strip that runs straight into the art', () => {
    expect(edgeBands(banded(6, ART_TOP + 6))).toBeNull()
  })

  it('leaves art that fills the top of the page', () => {
    expect(edgeBands(page(7, undefined))).toBeNull()
    const full = page(7)
    full.gray.fill(30, 0, 40 * W)
    expect(edgeBands(full)).toBeNull()
  })

  it('ignores a band too thin to be a title strip', () => {
    expect(edgeBands(banded(6, 10))).toBeNull()
  })
})

describe('withSeries', () => {
  beforeEach(() => {
    const kept = new Map<string, string>()
    vi.stubGlobal('localStorage', {
      getItem: (k: string) => kept.get(k) ?? null,
      setItem: (k: string, v: string) => void kept.set(k, v),
      clear: () => kept.clear(),
    })
  })

  it('lets a later chapter with too few pages reuse what the title showed before', () => {
    localStorage.clear()
    withSeries(buildTemplate(chapter(12, 5)), 'title-a')
    const reused = withSeries(buildTemplate(chapter(12, 0)), 'title-a')!
    expect(matchPage(reused, page(99, LOGO))).toEqual({ l: 0, t: 25 / H, r: 0, b: 0 })
    expect(matchPage(reused, page(99))).toBeNull()
  })

  it('keeps one title from borrowing another title\'s strips', () => {
    localStorage.clear()
    withSeries(buildTemplate(chapter(12, 5)), 'title-a')
    expect(withSeries(null, 'title-b')).toBeNull()
  })

  it('ignores a saved copy it cannot read', () => {
    localStorage.clear()
    localStorage.setItem('comic.adStrips.title-a', '{"w":256,"h":400,"edges":{"t":{"depth":25,"blocks":[{"i":0,"j":0,"v":"AAAA"}]}}}')
    expect(withSeries(null, 'title-a')).toBeNull()
    localStorage.setItem('comic.adStrips.title-a', 'not json')
    expect(withSeries(null, 'title-a')).toBeNull()
  })
})

describe('dropTouchedSides', () => {
  const strip = { l: 0, t: 0, r: 0, b: 0.08 }

  it('keeps the strip when text is clear of it', () => {
    expect(dropTouchedSides(strip, [{ left: 10, top: 20, width: 30, height: 40 }])).toEqual(strip)
  })

  it('drops the strip when a bubble reaches into it', () => {
    expect(dropTouchedSides(strip, [{ left: 10, top: 80, width: 30, height: 15 }])).toBeNull()
  })

  it('drops a strip a bubble sits right against', () => {
    expect(dropTouchedSides(strip, [{ left: 10, top: 70, width: 30, height: 21.5 }])).toBeNull()
  })

  it('drops only the touched side', () => {
    const both = { l: 0, t: 0.05, r: 0, b: 0.08 }
    expect(dropTouchedSides(both, [{ left: 10, top: 2, width: 30, height: 10 }])).toEqual({ l: 0, t: 0, r: 0, b: 0.08 })
  })
})

describe('mergeCrops', () => {
  it('takes the larger trim on each side', () => {
    expect(mergeCrops({ l: 0.02, t: 0, r: 0, b: 0.01 }, { l: 0, t: 0.03, r: 0, b: 0.08 })).toEqual({ l: 0.02, t: 0.03, r: 0, b: 0.08 })
    expect(mergeCrops(null, null)).toBeNull()
  })
})
