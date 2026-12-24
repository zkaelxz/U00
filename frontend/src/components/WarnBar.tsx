// WarnBar: one yellow (or red) bar with a message, at most one link or button, and an × to close.
import type { ReactNode } from 'react'

export function WarnBar({ children, action, onDismiss, dismissLabel = 'Dismiss', closeId, tone = 'warn', role = 'status', testId }: {
  children: ReactNode
  action?: ReactNode
  onDismiss?: () => void
  /** Names the × where several bars can show at once. */
  dismissLabel?: string
  /** The ×'s DOM id, for a host that moves the focus to it. */
  closeId?: string
  tone?: 'warn' | 'bad'
  role?: 'status' | 'alert'
  testId?: string
}) {
  return (
    <div className={tone === 'bad' ? 'warn-bar warn-bar-bad' : 'warn-bar'} role={role} data-testid={testId}>
      <span className="warn-bar-text">{children}</span>
      {action && <span className="warn-bar-action">{action}</span>}
      {onDismiss && (
        <button type="button" id={closeId} className="warn-bar-close" aria-label={dismissLabel} onClick={onDismiss}>
          <span aria-hidden="true">×</span>
        </button>
      )}
    </div>
  )
}
