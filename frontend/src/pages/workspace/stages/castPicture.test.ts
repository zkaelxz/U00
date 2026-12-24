import { describe, expect, it } from 'vitest'

import { boxAfterKey, boxProblem, centredBox, firstBox } from './castPicture'

const page = { width: 800, height: 1200 }
const strip = { width: 800, height: 12000 }

describe('the box that cuts a cast picture', () => {
  it('starts as a square near the top, however long the page is', () => {
    expect(firstBox(page)).toEqual({ x: 260, y: 100, w: 280, h: 280 })
    expect(firstBox(strip)).toEqual({ x: 260, y: 100, w: 280, h: 280 })
    // Whole pixels inside the page, however small it is: the server takes nothing else.
    expect(firstBox({ width: 41, height: 37 })).toEqual({ x: 14, y: 6, w: 13, h: 13 })
  })

  it('goes where the page is tapped, stopping at the edges', () => {
    const b = { x: 0, y: 0, w: 100, h: 60 }
    expect(centredBox(b, { x: 400, y: 600 }, page)).toEqual({ x: 350, y: 570, w: 100, h: 60 })
    expect(centredBox(b, { x: 795, y: 5 }, page)).toEqual({ x: 700, y: 0, w: 100, h: 60 })
  })

  it('moves with the arrow keys and sizes with Shift, and leaves other keys alone', () => {
    const b = { x: 100, y: 100, w: 200, h: 200 }
    expect(boxAfterKey(b, 'ArrowRight', false, page)).toEqual({ x: 116, y: 100, w: 200, h: 200 })
    expect(boxAfterKey(b, 'ArrowUp', false, page)).toEqual({ x: 100, y: 84, w: 200, h: 200 })
    expect(boxAfterKey(b, 'ArrowDown', true, page)).toEqual({ x: 100, y: 100, w: 200, h: 216 })
    expect(boxAfterKey(b, 'ArrowLeft', true, page)).toEqual({ x: 100, y: 100, w: 184, h: 200 })
    expect(boxAfterKey(b, 'Tab', false, page)).toBeNull()
    expect(boxAfterKey(b, 'Enter', false, page)).toBeNull()
  })

  it('says why a box the server would refuse can\'t be used', () => {
    expect(boxProblem({ x: 0, y: 0, w: 32, h: 32 })).toBeNull()
    expect(boxProblem({ x: 0, y: 0, w: 31, h: 200 })).toContain('at least 32 page pixels')
  })
})
