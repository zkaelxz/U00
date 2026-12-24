import { describe, expect, it } from 'vitest'

import { nextUnchecked } from './checkedLogic'

const pages = (...checked: boolean[]) => checked.map((c, i) => ({ id: i + 1, checked: c }))

describe('nextUnchecked', () => {
  it('takes the next unchecked page after this one', () => {
    expect(nextUnchecked(pages(true, false, true, false), 1)).toBe(2)
    expect(nextUnchecked(pages(true, false, true, false), 2)).toBe(4)
  })
  it('wraps round to the start', () => {
    expect(nextUnchecked(pages(false, true, true), 3)).toBe(1)
  })
  it('is null when every page is checked, and the page itself counts last', () => {
    expect(nextUnchecked(pages(true, true), 1)).toBeNull()
    expect(nextUnchecked(pages(true, false), 2)).toBe(2)
  })
})
