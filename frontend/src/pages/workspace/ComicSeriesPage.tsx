import { useState } from 'react'

import { openDramaFolder } from '../../api/library'
import type { DramaDetail } from '../../api/types'
import { ButtonLink } from '../../components/Button'
import { OpenFolderButton } from '../../components/OpenFolderButton'
import { Sheet } from '../../components/Sheet'
import { buttonClass } from '../../components/uiClasses'
import { routeHref } from '../../router'
import { ComicChapterList } from './ComicChapterList'
import { EpisodesList } from './EpisodesList'
import { JobPill } from './JobPill'
import { SeriesHead } from './SeriesHead'
import { TitleViewSwitch } from './TitleViewSwitch'
import type { TitleView } from './titleView'
import { useTitleProgress } from './useTitleProgress'

// A comic's series page (the Guided view): cover, details, Start reading, its chapters with read marks, and the series' titles.
// The stage routes are unchanged and All tools is one switch away.
export function ComicSeriesPage({ id, drama, onView }: { id: number; drama: DramaDetail; onView: (v: TitleView) => void }) {
  const { lineCount, translatedCount } = useTitleProgress(id, true)
  const [jobsEnded, setJobsEnded] = useState(0)
  const [menu, setMenu] = useState(false)
  const stage = (s: string, tab?: 'add' | 'glossary' | 'characters' | 'details') => routeHref({ name: 'drama', id, stage: s, ...(tab ? { tab } : {}) })

  return (
    <section className="workspace novel-title series-page" aria-label={`Title ${id} workspace`}>
      <header className="workspace-header">
        <ButtonLink href={routeHref({ name: 'library' })} variant="ghost" size="sm" className="ws-back" aria-label="Back to Library">
          <span aria-hidden="true">‹</span>
          <span className="ws-back-text" aria-hidden="true">Library</span>
        </ButtonLink>
        <JobPill dramaId={id} onFinished={() => setJobsEnded((n) => n + 1)} />
        <TitleViewSwitch view="simple" onChange={onView} />
      </header>
      <SeriesHead id={id} drama={drama}>
        <div className="actions title-actions">
          <ButtonLink href={routeHref({ name: 'comic', id, page: null })} variant="primary">Start reading</ButtonLink>
          <button type="button" className={buttonClass('secondary')} aria-haspopup="dialog" aria-label="More actions" onClick={() => setMenu(true)}>⋯</button>
        </div>
      </SeriesHead>
      <Sheet open={menu} title="More" onClose={() => setMenu(false)}>
        <div className="comic-more">
          <ButtonLink href={stage('source', 'add')}>Add pages</ButtonLink>
          <ButtonLink href={stage('translate', 'glossary')}>Glossary and characters</ButtonLink>
          <ButtonLink href={stage('translate', 'characters')}>Cast</ButtonLink>
          <ButtonLink href={stage('export')}>Export…</ButtonLink>
          <ButtonLink href={stage('source', 'details')}>Edit details</ButtonLink>
          <OpenFolderButton open={() => openDramaFolder(id)} title="Show this title's files on the PC" />
        </div>
      </Sheet>
      <ComicChapterList id={id} refresh={jobsEnded} />
      <section className="panel" aria-label="Titles in this series">
        <h2 className="source-subhead">Titles in this series</h2>
        <EpisodesList id={id} drama={drama} comic lineCount={lineCount} translatedCount={translatedCount} />
      </section>
    </section>
  )
}
