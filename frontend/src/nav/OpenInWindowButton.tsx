import type { ReactNode } from 'react'

import { buttonClass } from '../components/uiClasses'
import { openInNewWindow } from './popOut'

/** Opens the page being viewed in a slim second window; the address comes from the browser so a stage or tab is kept. */
export function OpenInWindowButton({ className, describedBy, children }: { className?: string; describedBy?: string; children: ReactNode }) {
  return (
    <button
      type="button"
      className={buttonClass('secondary', 'md', className)}
      data-testid="open-in-window"
      aria-describedby={describedBy}
      onClick={() => openInNewWindow(window.location.hash || '#/')}
    >
      {children}
    </button>
  )
}
