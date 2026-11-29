/* spendBannerLevel: when the admin shell bar warns about the month's paid-API spend against the spending warning amount. */

export type SpendLevel = 'near' | 'reached'

export const NEAR_CAP_FRACTION = 0.8

/** null when the warning is off (0), so it never nags. */
export function spendLevel(spendUsd: number, warnUsd: number): SpendLevel | null {
  if (!(warnUsd > 0)) return null
  if (spendUsd >= warnUsd) return 'reached'
  return spendUsd >= warnUsd * NEAR_CAP_FRACTION ? 'near' : null
}

export function spendBannerText(level: SpendLevel, spendUsd: number, warnUsd: number): string {
  const figures = `$${spendUsd.toFixed(2)} of $${warnUsd.toFixed(2)}`
  return level === 'reached'
    ? `This month's cloud AI spending has reached the warning amount (${figures}, estimated).`
    : `This month's cloud AI spending is close to the warning amount (${figures}, estimated).`
}
