import { useState } from 'react'

import { openDramaFolder } from '../../api/library'
import { coverUrl } from '../../api/metadata'
import type { DramaDetail } from '../../api/types'
import { Badge } from '../../components/Badge'
import { ButtonLink } from '../../components/Button'
import { OpenFolderButton } from '../../components/OpenFolderButton'
import { Sheet } from '../../components/Sheet'
import { buttonClass } from '../../components/uiClasses'
import { nameLang } from '../../hanScript'
import { routeHref } from '../../router'
import { SourceLink } from '../discover/ExternalLink'
import { ComicChapterList } from './ComicChapterList'
import { EpisodesList } from './EpisodesList'
import { JobPill } from './JobPill'
import { TitleViewSwitch } from './TitleViewSwitch'
import type { TitleView } from './titleView'
import { useTitleProgress } from './useTitleProgress'

// A comic's series page (the Guided view): cover, details, Start reading, its chapters with read marks, and the series' titles.
// The stage routes are unchanged and All tools is one switch away.
export function ComicSeriesPage({ id, drama, onView }: { id: number; drama: DramaDetail; onView: (v: TitleView) => void }) {
  const { lineCount, translatedCount } = useTitleProgress(id, true)
  const [jobsEnded, setJobsEnded] = useState(0)
  const [menu, setMenu] = useState(false)
  const [coverBroken, setCoverBroken] = useState(false)
  const title = drama.title_en || drama.title_zh || `Title #${id}`
  const original = drama.title_en && drama.title_zh && drama.title_zh !== drama.title_en ? drama.title_zh : null
  const stage = (s: string, tab?: 'add' | 'glossary' | 'details') => routeHref({ name: 'drama', id, stage: s, ...(tab ? { tab } : {}) })
  const facts = [drama.author, drama.publication_status].filter(Boolean)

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
      <div className="series-head">
        {drama.has_cover_art && !coverBroken && (
          <img className="series-cover" src={coverUrl(id)} alt="" onError={() => setCoverBroken(true)} />
        )}
        <div className="series-info">
          <h1 data-testid="drama-title" title={title} lang={nameLang(title, drama)}>{title}</h1>
          {original && <p className="muted series-original" lang={nameLang(original, drama)}>{original}</p>}
          <p className="muted series-facts">
            {facts.length > 0 && <>{facts.join(' · ')} · </>}
            <Badge kind="mediaType" value={drama.media_type} />
            <SourceLink href={drama.source_url} dramaId={id} className="series-site">Open on site ↗</SourceLink>
          </p>
          {drama.genre && <p className="muted">{drama.genre}</p>}
          {drama.summary && <p className="series-summary">{drama.summary}</p>}
          <div className="actions title-actions">
            <ButtonLink href={routeHref({ name: 'comic', id, page: null })} variant="primary">Start reading</ButtonLink>
            <button type="button" className={buttonClass('secondary')} aria-haspopup="dialog" aria-label="More actions" onClick={() => setMenu(true)}>⋯</button>
          </div>
        </div>
      </div>
      <Sheet open={menu} title="More" onClose={() => setMenu(false)}>
        <div className="comic-more">
          <ButtonLink href={stage('source', 'add')}>Add pages</ButtonLink>
          <ButtonLink href={stage('translate', 'glossary')}>Glossary and characters</ButtonLink>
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
