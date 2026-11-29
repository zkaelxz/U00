/* spendBannerLevel: when the admin shell bar warns about the month's paid-API spend against the monthly cap. */

export type SpendLevel = 'near' | 'reached'

export const NEAR_CAP_FRACTION = 0.8

/** null when no cap is set, so an uncapped month never nags. */
export function spendLevel(spendUsd: number, capUsd: number): SpendLevel | null {
  if (!(capUsd > 0)) return null
  if (spendUsd >= capUsd) return 'reached'
  return spendUsd >= capUsd * NEAR_CAP_FRACTION ? 'near' : null
}

export function spendBannerText(level: SpendLevel, spendUsd: number, capUsd: number): string {
  const figures = `$${spendUsd.toFixed(2)} of $${capUsd.toFixed(2)}`
  return level === 'reached'
    ? `This month's cloud AI spending has reached the monthly cap (${figures}, estimated).`
    : `This month's cloud AI spending is close to the monthly cap (${figures}, estimated).`
}
