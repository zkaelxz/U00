/*
 * "Open folder": asks the server to open a folder in the PC's file manager.
 * The routes behind it are PC only (the folder opens on the PC's own screen),
 * so from another device the button is not shown.
 */
import { useState, type ReactNode } from 'react'

import { useAction } from '../hooks/useAction'
import { usePcOnly } from '../hooks/usePcOnly'
import { ErrorBanner } from './ErrorBanner'
import { buttonClass } from './uiClasses'

export function OpenFolderButton({ open, size = 'md', className, title, describedBy, inside, children = 'Open folder' }: {
  // A background service has no desktop to open a window on: it answers { opened: false, folder } instead.
  open: () => Promise<unknown>
  size?: 'md' | 'sm'
  className?: string
  title?: string
  describedBy?: string
  // Where in that folder the file is, for the person who has to open it by hand.
  inside?: string
  children?: ReactNode
}) {
  const pc = usePcOnly()
  const [byHand, setByHand] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const action = useAction(async () => {
    setByHand(null)
    setCopied(false)
    const r = (await open()) as { opened?: boolean; folder?: string | null } | null
    if (r && r.opened === false && r.folder) setByHand(r.folder)
  })
  if (pc === 'remote') return null
  return (
    <>
      <button type="button" className={buttonClass('secondary', size, className)} disabled={action.busy} onClick={() => void action.run()} title={title} aria-describedby={describedBy}>
        {children}
      </button>
      <ErrorBanner error={action.error} onDismiss={action.clearError} />
      {byHand && (
        <div className="banner open-folder-notice" role="status">
          <div className="open-folder-notice-body">
            <strong>Open this folder yourself.</strong>
            <div className="muted">Baihe is running as a background service on this PC, so it can't open a window. Paste this path into File Explorer:</div>
            <input type="text" readOnly value={byHand} aria-label="Folder path" style={{ width: '100%' }}
              onFocus={(e) => e.currentTarget.select()} />
            {inside && <div className="muted">The file is in {inside} inside it.</div>}
            <button type="button" className={buttonClass('secondary', 'sm')} onClick={async () => {
              try {
                await navigator.clipboard.writeText(byHand)
                setCopied(true)
              } catch {
                setCopied(false)
              }
            }}>{copied ? 'Copied' : 'Copy path'}</button>
          </div>
          <button type="button" className="link" onClick={() => setByHand(null)}>Dismiss</button>
        </div>
      )}
    </>
  )
}
