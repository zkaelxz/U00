// The icon for which route made a title; its tooltip and label say it in words so the icon is never the only cue.
import type { ReactNode } from 'react'
import { iconProps } from './iconProps'

const ROUTES: Record<string, { label: string; paths: ReactNode }> = {
  // The same globe as Online on purpose: it came from there.
  browse: {
    label: 'Added from Browse',
    paths: <><circle cx="12" cy="12" r="9" /><path d="M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18" /></>,
  },
  // A grabbing hand, not a stop or pause sign.
  grab: {
    label: 'Added with Grab',
    paths: <path d="M8 12V6a1.5 1.5 0 0 1 3 0v5m0-1a1.5 1.5 0 0 1 3 0v1m0 0a1.5 1.5 0 0 1 3 0v4a6 6 0 0 1-6 6h-1a6 6 0 0 1-5-3l-2-4a1.5 1.5 0 0 1 3-1l1 1" />,
  },
  // A puzzle piece, not the Add plus.
  extension: {
    label: 'Added with the extension',
    paths: <path d="M10 4a2 2 0 1 1 4 0v2h4v4h-2a2 2 0 1 0 0 4h2v4h-4v-2a2 2 0 1 0-4 0v2H6v-4H4a2 2 0 1 1 0-4h2V6h4z" />,
  },
  // A chain link, not "copy".
  manual_url: {
    label: 'Added from a pasted link',
    paths: <path d="M10 14a4 4 0 0 0 6 0l3-3a4 4 0 0 0-6-6l-1 1M14 10a4 4 0 0 0-6 0l-3 3a4 4 0 0 0 6 6l1-1" />,
  },
}

/** Nothing for a title made before the route was kept, or one made by hand. */
export function AddedViaIcon({ via, withText = false }: { via: string | null | undefined; withText?: boolean }) {
  const route = via ? ROUTES[via] : undefined
  if (!route) return null
  const icon = (
    <span className="added-via" title={route.label} aria-label={route.label} role="img">
      <svg {...iconProps(16)}>
        {route.paths}
      </svg>
    </span>
  )
  return withText ? <span className="added-via-row">{icon}<span className="muted">{route.label}</span></span> : icon
}
