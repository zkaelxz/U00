import { describe, expect, it } from 'vitest'

import { menuStep, typeAheadIndex } from './popoverMenuLogic'

describe('menuStep', () => {
  it('wraps at both ends and jumps with Home and End', () => {
    expect(menuStep('ArrowDown', 2, 3)).toBe(0)
    expect(menuStep('ArrowUp', 0, 3)).toBe(2)
    expect(menuStep('ArrowDown', 0, 3)).toBe(1)
    expect(menuStep('Home', 2, 3)).toBe(0)
    expect(menuStep('End', 0, 3)).toBe(2)
  })

  it('starts from the first or last item when none has focus, and does nothing in an empty menu', () => {
    expect(menuStep('ArrowDown', -1, 3)).toBe(0)
    expect(menuStep('ArrowUp', -1, 3)).toBe(2)
    expect(menuStep('ArrowDown', -1, 0)).toBeNull()
  })
})

describe('typeAheadIndex', () => {
  const labels = ['▶ Play line', 'Edit details', 'Merge with next…', 'Mark checked', 'Mark wrong', 'Add note']

  it('moves to the next item starting with the letter, cycling on a repeat', () => {
    expect(typeAheadIndex(labels, 0, 'm')).toBe(2)
    expect(typeAheadIndex(labels, 2, 'm')).toBe(3)
    expect(typeAheadIndex(labels, 4, 'm')).toBe(2)
    expect(typeAheadIndex(labels, 4, 'mm')).toBe(2)
  })

  it('matches a typed word from the focused item on, whatever the case', () => {
    expect(typeAheadIndex(labels, 2, 'mark w')).toBe(4)
    expect(typeAheadIndex(labels, 3, 'MA')).toBe(3)
    expect(typeAheadIndex(labels, 0, 'z')).toBeNull()
    expect(typeAheadIndex(labels, 3, 'p')).toBe(0)
  })
})
