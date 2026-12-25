import { describe, expect, it } from 'vitest'

import type { AdminUser } from '../../types/adminUsers'
import { byPersonText, nextResetLabel, personLimits, spendBar } from './spendingModel'

const person = (over: Partial<AdminUser>): AdminUser => ({
  id: 1, email: 'alex@example.com', display_name: null, is_active: true,
  month_paid_spend_usd: 0, monthly_paid_cap_usd: null, ...over,
}) as AdminUser

describe('the Spending card', () => {
  it('names the next first of the month, in UTC, as the reset date', () => {
    expect(nextResetLabel(new Date('2026-12-24T12:00:00Z'))).toBe('1 Jan')
    expect(nextResetLabel(new Date('2026-02-28T23:59:00Z'))).toBe('1 Mar')
  })

  it('fills the bar against the cap and marks the warning amount', () => {
    expect(spendBar(36.4, 60, 50)).toEqual({
      usedPct: 61, warnPct: 83, tone: 'ok', label: '$36.40 of the $60.00 cap used; warning at $50.00',
    })
    expect(spendBar(52, 60, 50)?.tone).toBe('warn')
    expect(spendBar(75, 60, 50)).toMatchObject({ usedPct: 100, tone: 'bad' })
  })

  it('has no bar without a cap and no warning mark when the warning is off or above the cap', () => {
    expect(spendBar(10, 0, 20)).toBeNull()
    expect(spendBar(10, 60, 0)?.warnPct).toBeNull()
    expect(spendBar(10, 60, 80)?.warnPct).toBeNull()
  })

  it('lists each active person\'s spend, and a limit row for those with their own limit', () => {
    const users = [
      person({ id: 1, display_name: 'Alex Example', month_paid_spend_usd: 26.1 }),
      person({ id: 2, email: 'sam@example.com', month_paid_spend_usd: 3.1, monthly_paid_cap_usd: 10 }),
      person({ id: 3, email: 'gone@example.com', is_active: false, monthly_paid_cap_usd: 5 }),
    ]
    expect(byPersonText(users)).toBe('Alex Example $26.10 · sam@example.com $3.10')
    expect(personLimits(users)).toEqual([{ id: 2, label: "sam@example.com's limit", usd: '$10.00' }])
    expect(byPersonText([])).toBeNull()
  })

  it('puts the owner\'s spend at the PC first, so the people add up to the month', () => {
    const users = [
      person({ id: 2, display_name: 'Sam', month_paid_spend_usd: 3.1 }),
      person({ id: 3, display_name: 'Kim', month_paid_spend_usd: 7.2 }),
    ]
    expect(byPersonText(users, 26.1)).toBe('At the PC $26.10 · Sam $3.10 · Kim $7.20')
    expect(byPersonText([], 26.1)).toBe('At the PC $26.10')
    expect(byPersonText(users, 0)).toBe('Sam $3.10 · Kim $7.20')
  })
})
