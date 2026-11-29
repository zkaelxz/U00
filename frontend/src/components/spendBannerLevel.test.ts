import { describe, expect, it } from 'vitest'

import { spendBannerText, spendLevel } from './spendBannerLevel'

describe('spendLevel', () => {
  it('stays quiet below 80% of the cap and with no cap', () => {
    expect(spendLevel(31.99, 40)).toBeNull()
    expect(spendLevel(500, 0)).toBeNull()
  })

  it('warns from 80% and again at the cap', () => {
    expect(spendLevel(32, 40)).toBe('near')
    expect(spendLevel(39.99, 40)).toBe('near')
    expect(spendLevel(40, 40)).toBe('reached')
    expect(spendLevel(55, 40)).toBe('reached')
  })

  it('says the figures are estimates', () => {
    expect(spendBannerText('near', 33.5, 40)).toContain('$33.50 of $40.00, estimated')
  })
})
