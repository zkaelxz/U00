/** The head of an audio or video title's own page: back to the page that opened it, the cover, the name, one meta line, one status chip, the main buttons and the grouped ⋯ menu. */
import { useId, useState } from 'react'

import { nameLang } from '../../hanScript'
import { openDramaFolder } from '../../api/library'
import type { DramaDetail } from '../../api/types'
import { ButtonLink } from '../../components/Button'
import { DramaTile } from '../../components/DramaCards'
import { OpenFolderButton } from '../../components/OpenFolderButton'
import { Sheet } from '../../components/Sheet'
import { badgeClass, buttonClass } from '../../components/uiClasses'
import { titleOrigin } from '../../nav/navHistory'
import { routeHref } from '../../router'
import type { TitleOverview } from '../../types/workspace'
import { safeHref } from '../../safeHref'
import { SourceLink } from '../../components/ExternalLink'
import { AddSourceLink } from './AddSourceLink'
import { JobPill } from './JobPill'
import { readVerb } from '../../components/libraryView'
import { TitleMoreMenu } from './TitleMoreMenu'
import { TitleMainAction, WatchButton, type TitleProgressInput } from './TitleTop'
import { TitleViewSwitch } from './TitleViewSwitch'
import { titleSteps } from './stepModel'
import { metaLine, statusChip, titleHeading } from './titleOverviewModel'
import type { TitleView } from './titleView'

interface Props {
  id: number
  drama: DramaDetail
  title: string
  progress: TitleProgressInput
  /** Null until the Overview facts arrive (or when they can't be read). */
  facts: TitleOverview | null
  phone: boolean
  onJobFinished: () => void
  onView: (v: TitleView) => void
  /** Opens the Lines tab on its check queue. */
  onCheck: () => void
  /** Opens the Lines tab on All with its search box. */
  onSearch: () => void
}

export function TitleHead({ id, drama, title, progress, facts, phone, onJobFinished, onView, onCheck, onSearch }: Props) {
  const [menuOpen, setMenuOpen] = useState(false)
  const steps = titleSteps(progress)
  const englishDone = steps.find((s) => s.key === 'english')?.state === 'done'
  const current = steps.find((s) => s.state === 'current')
  const hasLines = (progress.lineCount ?? 0) > 0
  const heading = titleHeading(title, drama.episode_number)
  const meta = metaLine({ episode: drama.episode_number, sourceLanguage: drama.source_language, facts })
  const chip = statusChip(progress.riskCount, englishDone)
  const from = titleOrigin()
  const back = from
    ? { href: from.href, text: from.name || 'Back', label: from.name ? `Back to ${from.name}` : 'Back' }
    : { href: routeHref({ name: 'library' }), text: 'Library', label: 'Back to Library' }
  // Once every line has English the title can be watched, so Watch leads and the step still to do (Check, then Export)
  // follows it; before that the step to do leads, as it always has. A run under way keeps its own button and progress.
  // A title with no sound or video (lines from a transcript) has nothing to watch, so its step to do leads instead; the
  // button place waits for that answer so Watch never flashes in and out.
  const watchLeads = englishDone && !progress.flowOn && !!progress.audioReady
  const pending = !progress.flowOn && ((progress.lineCount === null && !progress.countFailed) || (englishDone && progress.audioReady === null))
  const verb = readVerb(drama)
  const playVerb = drama.original_media && verb !== 'Read' ? verb : null
  const ids = useId()
  const menu = (
    <div className="ws-actions title-menu">
      <p className="title-menu-group" id={`${ids}-make`}>Make</p>
      <div role="group" aria-labelledby={`${ids}-make`} className="ws-actions">
        {(progress.audioReady || hasLines) && (
          <ButtonLink href={routeHref({ name: 'drama', id, stage: 'source', tab: 'add' })} className="ws-menu-row">Add media</ButtonLink>
        )}
        {hasLines && <ButtonLink href={routeHref({ name: 'drama', id, stage: 'source', tab: 'transcribe' })} className="ws-menu-row">Redo transcription</ButtonLink>}
        {hasLines && <button type="button" className={buttonClass('secondary', 'md', 'ws-menu-row')} onClick={onSearch}>Search the lines</button>}
      </div>
      <p className="title-menu-group" id={`${ids}-manage`}>Manage</p>
      <div role="group" aria-labelledby={`${ids}-manage`} className="ws-actions">
        <ButtonLink href={routeHref({ name: 'drama', id, stage: 'source', tab: 'details' })} className="ws-menu-row">Details</ButtonLink>
        <OpenFolderButton open={() => openDramaFolder(id)} className="ws-menu-row ws-folder" title="Show this title's files on the PC" />
        {safeHref(drama.source_url)
          ? <SourceLink href={drama.source_url} dramaId={id} className={buttonClass('secondary', 'md', 'ws-menu-row ws-source')}>Open original page</SourceLink>
          : <AddSourceLink id={id} className={buttonClass('secondary', 'md', 'ws-menu-row ws-source-add')} />}
      </div>
      {phone && <TitleViewSwitch view="simple" onChange={onView} />}
    </div>
  )

  return (
    <header className={phone ? 'workspace-header title-home-head is-phone' : 'workspace-header title-home-head'}>
      <ButtonLink href={back.href} variant="ghost" size="sm" className="ws-back" aria-label={back.label}>
        <span aria-hidden="true">‹</span>
        <span className="ws-back-text">{back.text}</span>
      </ButtonLink>
      <div className="title-home-top">
        <div className="title-home-cover">
          <DramaTile d={drama} />
        </div>
        <div className="title-home-info">
          <div className="title-home-name">
            <h1 data-testid="drama-title" title={title} lang={nameLang(title, drama)}>{heading}</h1>
            <JobPill dramaId={id} onFinished={onJobFinished} />
            {!phone && <TitleViewSwitch view="simple" onChange={onView} />}
          </div>
          {meta && <p className="muted title-home-meta" data-testid="title-meta">{meta}</p>}
          {chip && <p className="title-home-chip"><span className={badgeClass('warn')} data-testid="title-status">{chip}</span></p>}
          <div className="title-home-actions">
            {pending ? (
              <span className="title-home-pending" aria-hidden="true" data-testid="title-main-pending" />
            ) : watchLeads ? (
              <>
                <WatchButton id={id} />
                {current && <TitleMainAction id={id} progress={progress} onCheck={onCheck} secondary />}
              </>
            ) : (
              <>
                <TitleMainAction id={id} progress={progress} onCheck={onCheck} />
                {/* Before English is done the step to do leads, but a title with a video or sound can still be played. */}
                {playVerb && <ButtonLink variant="secondary" href={routeHref({ name: 'watch', id })} data-testid="watch-original">{playVerb}</ButtonLink>}
              </>
            )}
            {phone ? (
              <button type="button" className={buttonClass('secondary', 'md', 'title-home-menu')} aria-label="Title actions" onClick={() => setMenuOpen(true)}>
                <span aria-hidden="true">⋯</span>
              </button>
            ) : (
              <TitleMoreMenu label={<span aria-hidden="true">⋯</span>} name="Title actions">{menu}</TitleMoreMenu>
            )}
          </div>
        </div>
      </div>
      {phone && (
        <Sheet open={menuOpen} title="Title actions" hideTitle onClose={() => setMenuOpen(false)}>
          {/* Open folder keeps the sheet open: closing it would drop the folder path it shows when the PC can't open it. */}
          <div onClick={(e) => { if ((e.target as Element).closest('a, button') && !(e.target as Element).closest('.ws-folder, .open-folder-notice, .title-view-switch')) setMenuOpen(false) }}>
            {menu}
          </div>
        </Sheet>
      )}
    </header>
  )
}
