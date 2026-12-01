import { useMemo } from 'react'
import { getReadingActivity } from '../../api/library'
import { useLoad } from '../../hooks/useLoad'
import type { ReadingActivityDay } from '../../types/library'

const DAYS = 91
// Fixed at module load: heatmap always shows the 13 weeks ending today.
const TODAY_ISO = new Date().toISOString().slice(0, 10)

function heatLevel(count: number): number {
  if (count === 0) return 0
  if (count < 3) return 1
  if (count < 7) return 2
  return 3
}

function buildGrid(heatmap: ReadingActivityDay[], todayIso: string) {
  const byDay = new Map(heatmap.map((d) => [d.day, d.count]))
  const today = new Date(todayIso)
  const dowToday = today.getDay()
  const totalCells = DAYS + dowToday
  const grid: { iso: string; count: number; pad: boolean }[] = []
  for (let i = totalCells - 1; i >= 0; i--) {
    const d = new Date(todayIso)
    d.setDate(d.getDate() - i)
    const iso = d.toISOString().slice(0, 10)
    const pad = i >= DAYS
    grid.push({ iso, count: pad ? 0 : (byDay.get(iso) ?? 0), pad })
  }
  return grid
}

type Cell = { iso: string; count: number; pad: boolean }

function Heatmap({ grid }: { grid: Cell[] }) {
  return (
    <div className="reading-stats-heatmap" aria-label="Reading activity heatmap">
      {grid.map(({ iso, count, pad }) => (
        <span
          key={iso}
          className={`reading-stats-cell${pad ? ' pad' : ` level-${heatLevel(count)}`}`}
          title={!pad && count > 0 ? `${iso}: ${count} session${count > 1 ? 's' : ''}` : iso}
          aria-label={!pad && count > 0 ? `${iso}: ${count}` : undefined}
        />
      ))}
    </div>
  )
}

export function ReadingStats() {
  const activity = useLoad(() => getReadingActivity(), 0)
  const grid = useMemo(() => buildGrid(activity.data?.heatmap ?? [], TODAY_ISO), [activity.data?.heatmap])
  if (!activity.data || (activity.data.active_days === 0 && activity.data.chapters_read === 0)) return null
  const { active_days, titles_read, chapters_read } = activity.data
  return (
    <section className="reading-stats" aria-labelledby="reading-stats-head">
      <h2 id="reading-stats-head" className="reading-stats-heading">Last 13 weeks</h2>
      <Heatmap grid={grid} />
      <dl className="reading-stats-tiles">
        <div className="reading-stats-tile">
          <dt>Active days</dt>
          <dd>{active_days}</dd>
        </div>
        <div className="reading-stats-tile">
          <dt>Titles read</dt>
          <dd>{titles_read}</dd>
        </div>
        <div className="reading-stats-tile">
          <dt>Chapters read</dt>
          <dd>{chapters_read}</dd>
        </div>
      </dl>
    </section>
  )
}
