import { describe, expect, it } from 'vitest'

import { boxInCrop, cropFromPixels } from './cropBounds'

// A w x h picture of `fill` with an inner box of `ink` between the given margins (in pixels).
function picture(w: number, h: number, margin: { l: number; t: number; r: number; b: number }, fill = [255, 255, 255], ink = [20, 20, 20]) {
  const data = new Uint8ClampedArray(w * h * 4)
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const inside = x >= margin.l && x < w - margin.r && y >= margin.t && y < h - margin.b
      const c = inside ? ink : fill
      data.set([c[0], c[1], c[2], 255], (y * w + x) * 4)
    }
  }
  return data
}

describe('cropFromPixels', () => {
  it('finds a white margin on each side, leaving a sliver', () => {
    const c = cropFromPixels(picture(100, 200, { l: 8, t: 12, r: 6, b: 10 }), 100, 200)!
    expect(c.l).toBeCloseTo(0.08 - 0.004, 2)
    expect(c.r).toBeCloseTo(0.06 - 0.004, 2)
    expect(c.t).toBeCloseTo(0.06 - 0.004, 2)
    expect(c.b).toBeCloseTo(0.05 - 0.004, 2)
  })

  it('also trims a black margin', () => {
    const c = cropFromPixels(picture(100, 100, { l: 10, t: 10, r: 10, b: 10 }, [0, 0, 0], [240, 240, 240]), 100, 100)!
    expect(c.l).toBeGreaterThan(0.05)
  })

  it('leaves a full-bleed page whole', () => {
    const data = picture(100, 100, { l: 0, t: 0, r: 0, b: 0 }, [255, 255, 255], [20, 20, 20])
    // Ink touching every edge except one white pixel in each corner: nothing blank to trim.
    for (const [x, y] of [[0, 0], [99, 0], [0, 99], [99, 99]]) data.set([255, 255, 255, 255], (y * 100 + x) * 4)
    expect(cropFromPixels(data, 100, 100)).toBeNull()
  })

  it('never trims more than 12% from one side', () => {
    const c = cropFromPixels(picture(100, 100, { l: 40, t: 0, r: 40, b: 0 }), 100, 100)!
    expect(c.l).toBeLessThanOrEqual(0.12)
  })

  it('leaves a flat page whole', () => {
    expect(cropFromPixels(picture(100, 100, { l: 50, t: 50, r: 50, b: 50 }), 100, 100)).toBeNull()
  })

  it('leaves a page whose corners differ whole', () => {
    const data = picture(100, 100, { l: 10, t: 10, r: 10, b: 10 })
    data.set([0, 0, 0, 255], 0)
    expect(cropFromPixels(data, 100, 100)).toBeNull()
  })
})

describe('boxInCrop', () => {
  it('moves a box into the trimmed page and scales it', () => {
    const b = boxInCrop({ left: 30, top: 40, width: 20, height: 10 }, { l: 0.1, t: 0.2, r: 0.1, b: 0 })
    expect(b.left).toBeCloseTo(25, 5)
    expect(b.top).toBeCloseTo(25, 5)
    expect(b.width).toBeCloseTo(25, 5)
    expect(b.height).toBeCloseTo(12.5, 5)
  })
})
