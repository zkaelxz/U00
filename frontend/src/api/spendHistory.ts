// Spend by month (api/routers/spend_history_routes.py).
// Types mirror SpendHistory in api/schemas/spend_history.py.
import { getJson, type Fetch } from './client'

export interface SpendBreakdownRow {
  key: string | null
  label: string
  is_other: boolean
  cost_usd: number
  calls: number
  unpriced_calls: number
  input_tokens: number
  output_tokens: number
  cache_read_tokens: number
}

interface SpendMonthRow {
  month: string
  cost_usd: number
  calls: number
  unpriced_calls: number
  input_tokens: number
  output_tokens: number
  cache_read_tokens: number
  overlaps_reset: boolean
  cap_counted_usd: number | null
}

export interface SpendHistory {
  months: SpendMonthRow[]
  selected_month: string | null
  cap_reset_at: string | null
  max_months: number
  by_category: SpendBreakdownRow[]
  by_operation: SpendBreakdownRow[]
  by_engine_model: SpendBreakdownRow[]
  by_title: SpendBreakdownRow[]
}

const BASE = '/api/settings/spend-history'

export const SPEND_HISTORY_CSV = `${BASE}/export.csv`

export const getSpendHistory = (month?: string, category?: string, f?: Fetch) => {
  const query = new URLSearchParams()
  if (month) query.set('month', month)
  if (category) query.set('category', category)
  const qs = query.toString()
  return getJson<SpendHistory>(qs ? `${BASE}?${qs}` : BASE, f)
}

const MONTH_NAMES = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** "2026-10" -> "Oct 2026". Pure string work, so the viewer's time zone never moves a UTC month. */
export function monthLabel(month: string): string {
  const m = /^(\d{4})-(\d{2})$/.exec(month)
  return m ? `${MONTH_NAMES[Number(m[2]) - 1] ?? m[2]} ${m[1]}` : month
}

/** Small amounts keep their cents-and-below detail so a $0.004 call is not shown as $0.00. */
export const money = (n: number) => `$${n.toFixed(n > 0 && n < 0.01 ? 4 : 2)}`
