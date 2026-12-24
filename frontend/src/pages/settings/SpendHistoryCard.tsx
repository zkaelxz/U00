/*
 * Settings > Spend history: paid-API spend by month, and what caused a month.
 * Read-only. Figures are the stored estimates the monthly cap also counts, so
 * re-costing past costs changes them. PC only, like the rest of the spend settings.
 */
import { useEffect, useState } from 'react'

import { getSpendHistory, monthLabel, money, SPEND_HISTORY_CSV, type SpendBreakdownRow, type SpendHistory } from '../../api/spendHistory'
import { Card } from '../../components/Card'
import { ButtonLink } from '../../components/Button'
import { ErrorBanner } from '../../components/ErrorBanner'
import { buttonClass } from '../../components/uiClasses'
import { unpricedCalls } from '../../helpText'

const TITLE = 'Spend history'

export function SpendHistoryCard() {
  return <History />
}

function History() {
  const [data, setData] = useState<SpendHistory | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(true)
  const [category, setCategory] = useState<string | undefined>(undefined)

  const fetchMonth = (month?: string, cat?: string) => {
    getSpendHistory(month, cat).then(
      (d) => {
        setData(d)
        setBusy(false)
      },
      (e: unknown) => {
        setError(e)
        setBusy(false)
      },
    )
  }
  const load = (month?: string, cat = category) => {
    setBusy(true)
    setError(null)
    fetchMonth(month, cat)
  }
  const pickCategory = (cat?: string) => {
    setCategory(cat)
    load(data?.selected_month ?? undefined, cat)
  }
  // Busy and no error already hold on mount, so the first fetch doesn't set them again.
  useEffect(() => fetchMonth(), [])

  const selected = data?.selected_month ?? null
  return (
    <Card title={TITLE} meta={data?.months.length ? `last ${data.max_months} months` : undefined} aria-label={TITLE}>
      <p className="muted">
        Estimates, priced from the app&rsquo;s price table. Same figures as the monthly cap, so applying past costs
        changes them.
      </p>
      {error ? <ErrorBanner error={error} /> : null}
      {data && data.months.length === 0 ? <p data-testid="spend-empty">No paid calls logged yet.</p> : null}
      {data && data.months.length > 0 ? (
        <>
          <table className="data-table" aria-label="Spend by month">
            <thead>
              <tr>
                <th>Month</th>
                <th>Spend</th>
                <th>Calls</th>
              </tr>
            </thead>
            <tbody>
              {data.months.map((m) => (
                <tr key={m.month}>
                  <td>
                    <button
                      type="button"
                      className={buttonClass('ghost')}
                      aria-pressed={m.month === selected}
                      disabled={busy}
                      onClick={() => load(m.month)}
                    >
                      {monthLabel(m.month)}
                    </button>
                  </td>
                  <td>
                    {money(m.cost_usd)}
                    {m.overlaps_reset && m.cap_counted_usd !== null ? (
                      <div className="muted">Cap counts {money(m.cap_counted_usd)} since reset</div>
                    ) : null}
                    <Unpriced calls={m.unpriced_calls} />
                  </td>
                  <td>{m.calls}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {selected ? (
            <div data-testid="spend-breakdown">
              <h2>{monthLabel(selected)}</h2>
              <CategoryChips rows={data.by_category} active={category} disabled={busy} onPick={pickCategory} />
              <Breakdown title="By operation" rows={data.by_operation} />
              <Breakdown title="By engine and model" rows={data.by_engine_model} />
              <Breakdown title="By title" rows={data.by_title} />
            </div>
          ) : null}
          <div className="actions">
            <ButtonLink variant="secondary" href={SPEND_HISTORY_CSV} download>
              Download CSV
            </ButtonLink>
          </div>
        </>
      ) : null}
    </Card>
  )
}

const CHIP_ORDER: [string, string][] = [
  ['comics', 'Comics'],
  ['grab', 'Grab'],
  ['live', 'Live'],
  ['video_audio', 'Videos and audio'],
  ['other', 'Other'],
]

function CategoryChips({ rows, active, disabled, onPick }: {
  rows: SpendBreakdownRow[]
  active: string | undefined
  disabled: boolean
  onPick: (category?: string) => void
}) {
  const spent = new Map(rows.map((r) => [r.key, r.cost_usd]))
  const total = rows.reduce((sum, r) => sum + r.cost_usd, 0)
  // "Other" only appears when something landed in it, so the usual four stay uncluttered.
  const chips = CHIP_ORDER.filter(([key]) => key !== 'other' || spent.has(key) || active === key)
  return (
    <div className="actions" role="group" aria-label="Filter by category">
      <button type="button" className={buttonClass('ghost')} aria-pressed={active === undefined} disabled={disabled} onClick={() => onPick()}>
        All {money(total)}
      </button>
      {chips.map(([key, label]) => (
        <button key={key} type="button" className={buttonClass('ghost')} aria-pressed={active === key} disabled={disabled} onClick={() => onPick(key)}>
          {label} {money(spent.get(key) ?? 0)}
        </button>
      ))}
    </div>
  )
}

function Unpriced({ calls }: { calls: number }) {
  return calls ? <div className="muted">Plus {unpricedCalls(calls)}</div> : null
}

function Breakdown({ title, rows }: { title: string; rows: SpendBreakdownRow[] }) {
  return (
    <table className="data-table" aria-label={title}>
      <thead>
        <tr>
          <th>{title}</th>
          <th>Spend</th>
          <th>Calls</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={`${r.is_other ? 'other' : r.label}`}>
            <td>{r.label}</td>
            <td>
              {money(r.cost_usd)}
              <Unpriced calls={r.unpriced_calls} />
            </td>
            <td>{r.calls}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}
