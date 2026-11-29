import { describe, expect, it } from 'vitest'
import { canReadSettings } from '../hooks/useSession'
import type { AuthMe } from '../api/auth'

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

describe('who may read the spend figures', () => {
  const session = (permissions: string[]) => ({
    status: 'ready' as const,
    me: { auth_enabled: true, signed_in: true, permissions } as AuthMe,
  })

  it('leaves a signed-in member without the admin settings out', () => {
    expect(canReadSettings(session(['library.read']))).toBe(false)
    expect(canReadSettings(session(['admin.settings']))).toBe(true)
  })
})
