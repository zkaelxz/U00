/** The Library tools Series fold: one row per series, opening the series' own page. */
import { useState } from 'react'

import { coverThumbUrl } from '../../api/metadata'
import { Badge } from '../../components/Badge'
import { plural } from '../../labels'
import { routeHref } from '../../router'
import './seriesRows.css'

const FIRST_ROWS = 5
const MAX_COVERS = 3

interface Row {
  id: number
  name: string
  dramas: { id: number; status: string | null }[]
  character_count: number
  glossary_term_count: number
  hidden_from_library?: boolean
}

// Multi-title series first: one-title series are usually import leftovers, and Array.sort is stable
// so the server's order holds inside each group.
// Zero counts are left out so most rows fit on one line, including on a phone.
const metaLine = (s: Row, done: number) => [
  plural(s.dramas.length, 'title'),
  done > 0 && `${done} translated`,
  s.character_count > 0 && plural(s.character_count, 'shared character'),
  s.glossary_term_count > 0 && plural(s.glossary_term_count, 'glossary term'),
].filter(Boolean).join(' · ')

const byTitleCount = (a: Row, b: Row) => Number(b.dramas.length > 1) - Number(a.dramas.length > 1)

export function SeriesRows<S extends Row>({ items, sharing }: { items: S[]; sharing: (row: S) => React.ReactNode }) {
  const [all, setAll] = useState(false)
  const sorted = [...items].sort(byTitleCount)
  const shown = all ? sorted : sorted.slice(0, FIRST_ROWS)
  return (
    <>
      <ul className="series-rows" aria-label="Series list">
        {shown.map((s) => {
          const done = s.dramas.filter((d) => d.status === 'translated').length
          return (
            <li key={s.id} className="series-row">
              <a className="series-row-link" href={routeHref({ name: 'series', id: s.id })}>
                <span className="series-row-covers" aria-hidden="true">
                  {s.dramas.slice(0, MAX_COVERS).map((d) => (
                    <img key={d.id} src={coverThumbUrl(d.id)} alt="" loading="lazy" onError={(e) => { e.currentTarget.style.visibility = 'hidden' }} />
                  ))}
                </span>
                <span className="series-row-text">
                  <strong>{s.name}{s.hidden_from_library && <> <Badge>Hidden from Library</Badge></>}</strong>
                  <span className="muted">{metaLine(s, done)}</span>
                </span>
              </a>
              {sharing(s)}
            </li>
          )
        })}
      </ul>
      {sorted.length > FIRST_ROWS && (
        <button type="button" className="link" aria-expanded={all} onClick={() => setAll((v) => !v)}>
          {all ? 'Show fewer' : `Show all ${sorted.length} series`}
        </button>
      )}
    </>
  )
}
