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
