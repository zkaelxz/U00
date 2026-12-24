import { describe, expect, it } from 'vitest'

import { badgeWords, phoneRows } from './phoneRows'

describe('phoneRows', () => {
  const tab = (id: string, group?: string) => ({ id, label: id.toUpperCase(), group })

  it('heads each run of tabs that share a group once', () => {
    const rows = phoneRows([tab('a', 'One'), tab('b', 'One'), tab('c', 'Two'), tab('d', 'One')])
    expect(rows.map((r) => [r.heading, r.tab.id])).toEqual([['One', 'a'], [null, 'b'], ['Two', 'c'], ['One', 'd']])
  })

  it('has no heading over a tab without a group, or in a list with none', () => {
    expect(phoneRows([tab('a', 'One'), tab('b')]).map((r) => r.heading)).toEqual(['One', null])
    expect(phoneRows([tab('a'), tab('b')]).map((r) => r.heading)).toEqual([null, null])
  })
})

describe('badgeWords', () => {
  it('says what the number counts', () => {
    expect(badgeWords({ attention: 2 })).toBe('2 to look at')
    expect(badgeWords({ attention: 3, attentionUnit: { shown: 'notes', spoken: 'coverage notes' } })).toBe('3 notes')
  })

  it('is nothing with nothing to look at', () => {
    expect(badgeWords({})).toBeNull()
    expect(badgeWords({ attention: 0 })).toBeNull()
  })
})
