/** The All tools title's actions: the rows of the header's More menu, which a phone shows in its Title actions sheet. */
import { useId, useRef, type MouseEvent, type ReactNode } from 'react'

import { openDramaFolder } from '../../api/library'
import type { DramaDetail } from '../../api/types'
import { ButtonLink } from '../../components/Button'
import { OpenFolderButton } from '../../components/OpenFolderButton'
import { buttonClass } from '../../components/uiClasses'
import { useDetailsMenu } from '../../hooks/useDetailsMenu'
import { OpenInWindowButton } from '../../nav/OpenInWindowButton'
import { isPopOutWindow } from '../../nav/popOut'
import { routeHref } from '../../router'
import { isComicType } from '../comic/comicLogic'
import { safeHref } from '../../safeHref'
import { SourceLink } from '../../components/ExternalLink'
import { AddSourceLink } from './AddSourceLink'
import { readVerb } from '../../components/libraryView'

const ROW = buttonClass('secondary', 'md', 'ws-menu-row')

// The hint is drawn inside the row so the whole row is the target, but kept out of the name ("Read", not "Read Read
// the lines…") and given as the description instead.
function RowText({ label, hint, hintId }: { label: string; hint: string; hintId: string }) {
  return (
    <>
      <span className="ws-menu-label">{label}</span>
      <span className="ws-menu-hint" id={hintId} aria-hidden="true">{hint}</span>
    </>
  )
}

/** Every title has Read (or Start reading), plus Watch or Listen where there is something to play, so the list is never empty, also from another device in a pop-out. */
export function TitleActionRows({ id, drama }: { id: number; drama: DramaDetail }) {
  const ids = useId()
  const hintId = (row: string) => `${ids}-${row}`
  const comic = isComicType(drama.media_type)
  const read = comic
    ? { label: 'Start reading', hint: 'Open the pages in the reader' }
    : { label: 'Read', hint: "Read the title's lines from the start" }
  const verb = readVerb(drama)
  const play = verb === 'Read' || !drama.original_media ? null : { label: verb, hint: verb === 'Watch' ? 'Play the video with its lines' : 'Play the sound with its lines' }
  return (
    <div className="ws-actions">
      {play && (
        <ButtonLink href={routeHref({ name: 'watch', id })} className="ws-menu-row ws-watch" aria-describedby={hintId('watch')}>
          <RowText {...play} hintId={hintId('watch')} />
        </ButtonLink>
      )}
      <ButtonLink
        href={routeHref({ name: comic ? 'comic' : 'read', id, page: null })}
        className="ws-menu-row ws-read"
        data-testid="header-open"
        aria-describedby={hintId('read')}
      >
        <RowText {...read} hintId={hintId('read')} />
      </ButtonLink>
      {!comic && (
        <ButtonLink href={routeHref({ name: 'follow', id })} className="ws-menu-row ws-follow" aria-describedby={hintId('follow')}>
          <RowText label="Follow along" hint="The lines in time with sound from another app" hintId={hintId('follow')} />
        </ButtonLink>
      )}
      <OpenFolderButton open={() => openDramaFolder(id)} className="ws-menu-row ws-folder" describedBy={hintId('folder')}>
        <RowText label="Open folder" hint="Show this title's files on the PC" hintId={hintId('folder')} />
      </OpenFolderButton>
      {safeHref(drama.source_url) ? (
        <SourceLink href={drama.source_url} dramaId={id} className={`${ROW} ws-source`} aria-describedby={hintId('source')}>
          <RowText label="Open original page" hint="The page this title came from, in a new tab" hintId={hintId('source')} />
        </SourceLink>
      ) : (
        <AddSourceLink id={id} className={`${ROW} ws-source-add`} describedBy={hintId('source')}>
          <RowText label="Add a source link" hint="Note the page this title came from" hintId={hintId('source')} />
        </AddSourceLink>
      )}
      {!isPopOutWindow() && (
        <OpenInWindowButton className="ws-menu-row" describedBy={hintId('window')}>
          <RowText label="Open in new window ↗" hint="This page in a second, slimmer window" hintId={hintId('window')} />
        </OpenInWindowButton>
      )}
    </div>
  )
}

// A row press closes the menu, except Open folder's: its notice with the folder path to copy is drawn in the menu.
const keepsMenuOpen = (target: Element) => !!target.closest('.ws-folder, .open-folder-notice')

/** The header's More menu, anchored to its right edge; Esc or a click elsewhere closes it and Esc returns to More. */
export function TitleMoreMenu({ children, label = 'More', name }: { children: ReactNode; label?: ReactNode; name?: string }) {
  const ref = useDetailsMenu()
  const summary = useRef<HTMLElement>(null)
  const onClick = (e: MouseEvent) => {
    const menu = ref.current
    const target = e.target as Element
    if (!menu || keepsMenuOpen(target) || !target.closest('a, button')) return
    menu.open = false
    // After the row's own work: a row that moves the focus (Add a source link to its field) keeps it; one that
    // leaves it on itself (a new tab or window) would leave it in the closed panel, so it goes back to More.
    setTimeout(() => {
      if (menu.contains(document.activeElement) && document.activeElement !== summary.current) summary.current?.focus()
    })
  }
  return (
    <details className="ws-more-menu" ref={ref}>
      <summary ref={summary} className={buttonClass('secondary', 'sm', 'ws-more-summary')} aria-label={name}>{label}</summary>
      <div className="ws-more-panel" onClick={onClick}>
        {children}
      </div>
    </details>
  )
}
