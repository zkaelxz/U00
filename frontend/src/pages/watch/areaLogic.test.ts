import { describe, expect, it } from 'vitest'

import { boxFromDrag, pictureRect } from './areaLogic'

describe('pictureRect', () => {
  it('leaves bars above and below a wide picture in a tall player', () => {
    expect(pictureRect({ left: 0, top: 0, width: 400, height: 400 }, 1600, 900)).toEqual({ left: 0, top: 87.5, width: 400, height: 225 })
  })
  it('uses the whole element before the video size is known', () => {
    const el = { left: 5, top: 5, width: 100, height: 50 }
    expect(pictureRect(el, 0, 0)).toBe(el)
  })
})

describe('boxFromDrag', () => {
  const pic = { left: 100, top: 100, width: 200, height: 100 }
  it('gives fractions of the picture whichever way the drag goes', () => {
    expect(boxFromDrag(pic, { x: 200, y: 150 }, { x: 150, y: 120 })).toEqual({ x: 0.25, y: 0.2, w: 0.25, h: 0.3 })
  })
  it('stops at the picture edge', () => {
    const b = boxFromDrag(pic, { x: 250, y: 150 }, { x: 900, y: 900 })
    expect(b).toEqual({ x: 0.75, y: 0.5, w: 0.25, h: 0.5 })
  })
  it('ignores a tap', () => {
    expect(boxFromDrag(pic, { x: 150, y: 150 }, { x: 151, y: 151 })).toBeNull()
  })
})

import { panelWidth, placePanel } from './areaLogic'

describe('placePanel', () => {
  const pic = { left: 0, top: 0, width: 1000, height: 500 }
  const size = { width: 200, height: 60 }
  it('goes right of the box when there is room', () => {
    expect(placePanel(pic, { left: 100, top: 100, width: 100, height: 50 }, size)).toEqual({ left: 208, top: 100 })
  })
  it('goes left when the box is at the right edge', () => {
    expect(placePanel(pic, { left: 850, top: 100, width: 140, height: 50 }, size)).toEqual({ left: 642, top: 100 })
  })
  it('never lands in the bottom strip where subtitles and controls sit', () => {
    const p = placePanel(pic, { left: 400, top: 380, width: 200, height: 40 }, size)
    expect(p.top + size.height).toBeLessThanOrEqual(500 * 0.78)
  })
  it('on a narrow picture goes below the box first', () => {
    const narrow = { left: 0, top: 0, width: 320, height: 300 }
    expect(placePanel(narrow, { left: 20, top: 20, width: 100, height: 30 }, { width: 160, height: 40 })).toEqual({ left: 20, top: 58 })
  })
  it('on a narrow picture goes above when below is the subtitle strip', () => {
    const narrow = { left: 0, top: 0, width: 320, height: 300 }
    expect(placePanel(narrow, { left: 20, top: 180, width: 100, height: 30 }, { width: 160, height: 40 })).toEqual({ left: 20, top: 132 })
  })
})

describe('panelWidth', () => {
  it('follows the box, within reason', () => {
    const pic = { left: 0, top: 0, width: 1000, height: 500 }
    expect(panelWidth(pic, { left: 0, top: 0, width: 50, height: 20 })).toBe(160)
    expect(panelWidth(pic, { left: 0, top: 0, width: 250, height: 20 })).toBe(250)
    expect(panelWidth(pic, { left: 0, top: 0, width: 900, height: 20 })).toBe(320)
    expect(panelWidth({ ...pic, width: 200 }, { left: 0, top: 0, width: 300, height: 20 })).toBe(184)
  })
})
