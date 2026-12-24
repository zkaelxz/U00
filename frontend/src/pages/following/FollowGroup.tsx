/** One group of Tracked series: its heading, its grid and its cards. The PC's series and the phone's own look the same. */
import { useId, type ComponentProps, type CSSProperties, type ReactNode } from 'react'

import { Paged } from '../../components/ShowMore'
import { buttonClass } from '../../components/uiClasses'
import { cardId } from './followingModel'
import type { FollowView } from './followView'

export function FollowGroup<T>({ title, items, view, query, card, testId, children }: {
  title: string
  items: T[]
  view: FollowView
  query: string
  card: (item: T) => ReactNode
  testId?: string
  // Below the grid.
  children?: ReactNode
}) {
  const id = useId()
  if (items.length === 0) return null
  return (
    <section aria-labelledby={id} className="following-group" data-testid={testId}>
      <h2 id={id}>{title}</h2>
      <Paged items={items} resetKey={query}>
        {(visible) => (
          <ul className={`following-grid mode-${view.mode}`} style={view.cols ? ({ '--following-cols': view.cols } as CSSProperties) : undefined} aria-labelledby={id}>
            {visible.map(card)}
          </ul>
        )}
      </Paged>
      {children}
    </section>
  )
}

export function FollowCard({ row, view, link, cover, resume, onOptions, children }: {
  row: { key: string; title: string; unread: number }
  view: FollowView
  link: ComponentProps<'a'>
  cover: ReactNode
  // The Continue control, when there is a place to go back to.
  resume?: ReactNode
  onOptions: () => void
  // The lines under the title.
  children: ReactNode
}) {
  return (
    <li id={cardId(row.key)} className="following-card">
      <a className="following-open" {...link}>
        <span className="following-cover">{cover}</span>
        <strong>{row.title}</strong>
        {children}
      </a>
      {view.showUnread && row.unread > 0 && (
        <span className="following-unread" role="img" aria-label={`${row.unread} new chapter${row.unread === 1 ? '' : 's'}`}>{row.unread}</span>
      )}
      {view.showContinue && resume}
      <button type="button" className={buttonClass('secondary', 'sm', 'following-options')} aria-haspopup="dialog" aria-label={`Options for ${row.title}`} onClick={onOptions}>Options</button>
    </li>
  )
}
