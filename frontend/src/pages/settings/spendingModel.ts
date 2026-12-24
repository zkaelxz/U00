// The Settings > Costs Spending card's figures: the month bar and its marks, when the month resets, and each person's spend and limit.
import type { AdminUser } from '../../types/adminUsers'

const usd = (n: number) => `$${n.toFixed(2)}`

/** "1 Jan": the next first of the month, in UTC like the monthly cap's month. */
export function nextResetLabel(now: Date): string {
  const next = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() + 1, 1))
  return next.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' })
}

export type SpendBar = {
  usedPct: number // 0..100, a spend past the cap fills the bar
  warnPct: number | null // where the Spending warning sits, when it is set and below the cap
  tone: 'ok' | 'warn' | 'bad'
  label: string
}

/** The bar under the month line; null with no cap, since there is nothing to fill. */
export function spendBar(countedUsd: number, capUsd: number, warnUsd: number): SpendBar | null {
  if (!(capUsd > 0)) return null
  const pct = (n: number) => Math.min(100, Math.max(0, Math.round((n / capUsd) * 100)))
  const warnPct = warnUsd > 0 && warnUsd < capUsd ? pct(warnUsd) : null
  const tone = countedUsd >= capUsd ? 'bad' : warnUsd > 0 && countedUsd >= warnUsd ? 'warn' : 'ok'
  const warnText = warnPct !== null ? `; warning at ${usd(warnUsd)}` : ''
  return { usedPct: pct(countedUsd), warnPct, tone, label: `${usd(countedUsd)} of the ${usd(capUsd)} cap used${warnText}` }
}

const personName = (u: AdminUser) => u.display_name || u.email

/**
 * "At the PC $26.10 · Sam $3.10": the owner's spend at the PC (logged for no account), then every active
 * person's, counted like the cap so they add up to it; null with nothing to list.
 */
export function byPersonText(users: AdminUser[], atPcUsd = 0): string | null {
  const parts = users.filter((u) => u.is_active).map((u) => `${personName(u)} ${usd(u.month_paid_spend_usd ?? 0)}`)
  if (atPcUsd > 0) parts.unshift(`At the PC ${usd(atPcUsd)}`)
  return parts.length > 0 ? parts.join(' · ') : null
}

export type PersonLimit = { id: number; label: string; usd: string }

/** One row per person with their own monthly limit, as set on their People row. */
export function personLimits(users: AdminUser[]): PersonLimit[] {
  return users
    .filter((u) => u.is_active && u.monthly_paid_cap_usd != null)
    .map((u) => ({ id: u.id, label: `${personName(u)}'s limit`, usd: usd(u.monthly_paid_cap_usd as number) }))
}
