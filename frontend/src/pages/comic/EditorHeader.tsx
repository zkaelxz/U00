/* The comic editor's top: where the page sits, its name and status, and the buttons that act on the whole page. */
import { useMemo, type MouseEvent, type ReactNode } from 'react'

import { api } from '../../api/client'
import { ButtonLink } from '../../components/Button'
import { useLoad } from '../../hooks/useLoad'
import { Breadcrumbs } from '../../nav/BreadcrumbNav'
import { routeCrumbs } from '../../nav/breadcrumbs'
import { routeHref } from '../../router'
import { FindReplace } from './FindReplace'

export function EditorHeader({ id, page, heading, status, onFollow, children }: {
  id: number
  page: number
  /** Chapter and page; the title's name is put in front once it loads. */
  heading: string
  status: ReactNode
  /** Sees every link out of the editor, so unapplied text can hold it back. */
  onFollow: (href: string, e: MouseEvent) => void
  children: ReactNode
}) {
  // useLoad refetches whenever its loader changes, so it must be stable per id.
  const load = useMemo(() => () => api.getDrama(id), [id])
  const { data } = useLoad(load, 0)
  const title = data ? data.title_en || data.title_zh || `Title #${id}` : null
  const reader = routeHref({ name: 'comic', id, page })
  return (
    <>
      <Breadcrumbs crumbs={routeCrumbs({ name: 'comic-edit', id, page }, { title })} onFollow={onFollow} />
      <header className="ce-top">
        <div>
          <h1 className="ce-title">{[title, heading].filter(Boolean).join(' · ')}</h1>
          <div className="ce-status">
            {status}
            <FindReplace id={id} />
          </div>
        </div>
        <div className="ce-actions">
          <ButtonLink href={reader} onClick={(e) => onFollow(reader, e)}>Back to reader</ButtonLink>
          {children}
        </div>
      </header>
    </>
  )
}
