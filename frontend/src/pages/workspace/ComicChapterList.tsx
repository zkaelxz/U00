import { useEffect, useState } from 'react'

import { comicApi } from '../../api/comic'
import { buttonClass } from '../../components/uiClasses'
import { routeHref } from '../../router'
import { chapterRows, type ChapterRow } from '../comic/chapterLogic'

type Filter = 'all' | 'unread' | 'bookmarked'
const FILTERS: { id: Filter; label: string }[] = [
  { id: 'all', label: 'All' },
  { id: 'unread', label: 'Unread' },
  { id: 'bookmarked', label: 'Bookmarked' },
]
// A long series lists its first rows and offers the rest, so the page opens quickly.
const FIRST_ROWS = 100

/** The comic's own chapters on its series page, with read marks; each opens the reader on that chapter's first page. */
// `refresh` changes when a job ends, so pages the job added show up without a reload.
export function ComicChapterList({ id, refresh = 0 }: { id: number; refresh?: number }) {
  const [rows, setRows] = useState<ChapterRow[]>([])
  const [filter, setFilter] = useState<Filter>('all')
  const [newestFirst, setNewestFirst] = useState(false)
  const [all, setAll] = useState(false)

  useEffect(() => {
    let cancelled = false
    // A failed read leaves the list out; Start reading above still reaches every page.
    comicApi.pages(id).then((r) => !cancelled && setRows(chapterRows(r.pages, r.chapters)), () => undefined)
    return () => {
      cancelled = true
    }
  }, [id, refresh])

  if (rows.length === 0) return null
  const unread = rows.filter((r) => !r.read).length
  const shown = rows
    .filter((r) => (filter === 'unread' ? !r.read : filter === 'bookmarked' ? r.bookmarked : true))
    .sort((a, b) => (newestFirst ? b.page - a.page : a.page - b.page))
  const listed = all ? shown : shown.slice(0, FIRST_ROWS)
  return (
    <section className="series-chapters" aria-label="Chapters">
      <div className="series-chapters-head">
        <h2 className="source-subhead">{`${rows.length} chapters · ${unread} unread`}</h2>
        <div role="group" aria-label="Show chapters" className="series-chapters-filters">
          {FILTERS.map((f) => (
            <button key={f.id} type="button" className={buttonClass(filter === f.id ? 'primary' : 'secondary', 'sm')} aria-pressed={filter === f.id} onClick={() => setFilter(f.id)}>{f.label}</button>
          ))}
        </div>
        <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => setNewestFirst((v) => !v)}>
          {newestFirst ? 'Newest first' : 'Oldest first'}
        </button>
      </div>
      <ul className="chapters-list episodes-list" aria-label="Chapters">
        {listed.map((r) => (
          <li key={r.id} className="chapters-item">
            <a className="chapters-row episodes-row series-chapter" data-read={r.read || undefined} href={routeHref({ name: 'comic', id, page: r.page })}>
              <span className="series-chapter-dot" aria-label={r.read ? 'Read' : 'Unread'} />
              <span className="chapters-title">{r.label}</span>
              <span className="chapters-meta muted">{r.meta}{r.bookmarked ? ' · Bookmarked' : ''}</span>
            </a>
          </li>
        ))}
      </ul>
      {!all && shown.length > FIRST_ROWS && (
        <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => setAll(true)}>{`Show all ${shown.length}`}</button>
      )}
    </section>
  )
}
