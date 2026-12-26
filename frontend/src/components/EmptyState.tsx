/** What a page shows in place of its list: one sentence and one way on. */
import type { ReactNode } from 'react'

import { buttonClass } from './uiClasses'

// 'first-run': nothing made yet. 'filtered': a search or filter hides everything. 'blocked': this person or link can't have any.
type Props = { children: ReactNode; testId?: string } & (
  | { variant: 'first-run' | 'blocked'; action?: ReactNode }
  | { variant: 'filtered'; onClear: () => void }
)

export function EmptyState(props: Props) {
  return (
    <div className="empty-state" data-testid={props.testId}>
      <p className="muted" role={props.variant === 'blocked' ? 'status' : undefined}>{props.children}</p>
      {props.variant === 'filtered'
        ? <button type="button" className={buttonClass('ghost', 'sm')} onClick={props.onClear}>Clear filters</button>
        : props.action}
    </div>
  )
}
