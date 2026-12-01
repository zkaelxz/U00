import { describe, expect, it } from 'vitest'

import { buildTemplate, dropTouchedSides, matchPage, mergeCrops, type GraySample } from './adStrips'

const W = 40
const H = 100

// A page of seeded noise standing in for story art, with an optional banner (the same stripes on every page) at the bottom.
function page(seed: number, banner: { bottom?: number; top?: number } = {}, tweak?: (g: Uint8ClampedArray) => void): GraySample {
  const gray = new Uint8ClampedArray(W * H)
  let s = seed * 9301 + 49297
  for (let i = 0; i < gray.length; i++) {
    s = (s * 9301 + 49297) % 233280
    gray[i] = 60 + (s % 140)
  }
  const stripe = (y: number) => ((y >> 1) % 2 ? 20 : 235)
  for (let k = 0; k < (banner.bottom ?? 0); k++) for (let x = 0; x < W; x++) gray[(H - 1 - k) * W + x] = stripe(k) - (x % 5)
  for (let k = 0; k < (banner.top ?? 0); k++) for (let x = 0; x < W; x++) gray[k * W + x] = stripe(k + 1) - (x % 3)
  tweak?.(gray)
  return { w: W, h: H, gray }
}

const chapter = (n: number, banner: { bottom?: number; top?: number }) => Array.from({ length: n }, (_, i) => page(i + 1, banner))

describe('buildTemplate', () => {
  it('finds a banner that repeats on every page', () => {
    const t = buildTemplate(chapter(8, { bottom: 8 }))!
    expect(t.edges.b?.length).toBe(8)
    expect(t.edges.t).toBeUndefined()
  })

  it('finds strips on two edges at once', () => {
    const t = buildTemplate(chapter(6, { bottom: 6, top: 5 }))!
    expect(Object.keys(t.edges).sort()).toEqual(['b', 't'])
  })

  it('finds nothing in a chapter whose edges all differ', () => {
    expect(buildTemplate(chapter(8, {}))).toBeNull()
  })

  it('needs enough pages to call a strip a repeat', () => {
    expect(buildTemplate(chapter(3, { bottom: 8 }))).toBeNull()
  })

  it('ignores a strip thinner than a running title', () => {
    expect(buildTemplate(chapter(8, { bottom: 2 }))).toBeNull()
  })

  it('does not take a flat margin for an ad', () => {
    const flat = Array.from({ length: 8 }, (_, i) => page(i + 1, {}, (g) => g.fill(255, (H - 8) * W)))
    expect(buildTemplate(flat)).toBeNull()
  })

  it('still finds the banner when a minority of pages lack it', () => {
    const pages = [...chapter(6, { bottom: 8 }), page(50), page(51)]
    expect(buildTemplate(pages)?.edges.b?.length).toBe(8)
  })

  it('tolerates a changing page number inside the banner', () => {
    const pages = Array.from({ length: 8 }, (_, i) => page(i + 1, { bottom: 8 }, (g) => g.fill(i * 20, (H - 7) * W, (H - 7) * W + 2)))
    expect(buildTemplate(pages)?.edges.b?.length).toBe(8)
  })
})

describe('matchPage', () => {
  const t = buildTemplate(chapter(8, { bottom: 8 }))!

  it('gives the share of the page the banner covers', () => {
    expect(matchPage(t, page(99, { bottom: 8 }))).toEqual({ l: 0, t: 0, r: 0, b: 0.08 })
  })

  it('leaves a page without the banner whole', () => {
    expect(matchPage(t, page(99))).toBeNull()
  })

  it('leaves a page of another size whole', () => {
    expect(matchPage(t, { ...page(99, { bottom: 8 }), h: H + 1 })).toBeNull()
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
