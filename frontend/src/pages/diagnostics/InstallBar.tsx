import type { ReactNode } from 'react'

/**
 * A missing tool's install prompt: one thin bar with its name and Install button, so what needs fixing is in view
 * without opening anything. The intro folds away; progress, the result and the confirm step stay on the bar.
 */
export function InstallBar({ title, testId, className, tone = 'warn', intro, actions, children }: {
  title: string
  testId: string
  className?: string
  /** 'warn' while the tool is missing; 'plain' for a tool that is already installed. */
  tone?: 'warn' | 'plain'
  intro?: ReactNode
  actions?: ReactNode
  children?: ReactNode
}) {
  return (
    <div className={['install-bar', tone === 'warn' && 'install-bar-warn', className].filter(Boolean).join(' ')}
      data-testid={testId} role="group" aria-label={title}>
      <div className="install-bar-row">
        <strong className="install-bar-title">{title}</strong>
        {actions && <div className="install-bar-actions">{actions}</div>}
      </div>
      {intro && (
        <details className="install-bar-intro">
          <summary>What this does</summary>
          <p className="muted">{intro}</p>
        </details>
      )}
      {children}
    </div>
  )
}
