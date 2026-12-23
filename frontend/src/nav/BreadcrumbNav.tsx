import type { MouseEvent } from 'react'

import type { Crumb } from './breadcrumbs'
import './breadcrumbs.css'

export function Breadcrumbs({ crumbs, onFollow }: {
  crumbs: Crumb[]
  /** Lets a page with unsaved work hold a link back. */
  onFollow?: (href: string, e: MouseEvent) => void
}) {
  if (crumbs.length === 0) return null
  return (
    <nav aria-label="Breadcrumb" className="crumbs">
      <ol>
        {crumbs.map((c, i) => {
          const last = i === crumbs.length - 1
          return (
            <li key={i} className={last ? 'crumb crumb-current' : 'crumb'}>
              {last || !c.href ? (
                <span aria-current={last ? 'page' : undefined} title={c.label}><span className="crumb-text">{c.label}</span></span>
              ) : (
                <a href={c.href} title={c.label} onClick={onFollow && ((e) => onFollow(c.href!, e))}><span className="crumb-text">{c.label}</span></a>
              )}
            </li>
          )
        })}
      </ol>
    </nav>
  )
}
