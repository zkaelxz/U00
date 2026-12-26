import { useState, type ReactNode } from 'react'

import { coverUrl } from '../../api/metadata'
import type { DramaDetail } from '../../api/types'
import { Badge } from '../../components/Badge'
import { nameLang } from '../../hanScript'
import { SourceLink } from '../../components/ExternalLink'
import { isComicType } from '../comic/comicLogic'
import { DownloadNewSwitch } from './DownloadNewSwitch'
import { EnglishAsIReadSelect } from './EnglishAsIReadSelect'

/** The cover, names, facts and description at the top of a comic's or novel's series page; `children` are its buttons. */
export function SeriesHead({ id, drama, children }: { id: number; drama: DramaDetail; children: ReactNode }) {
  const [coverBroken, setCoverBroken] = useState(false)
  const title = drama.title_en || drama.title_zh || `Title #${id}`
  const original = drama.title_en && drama.title_zh && drama.title_zh !== drama.title_en ? drama.title_zh : null
  const facts = [drama.author, drama.publication_status].filter(Boolean)
  return (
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
        {children}
        {isComicType(drama.media_type) && <EnglishAsIReadSelect dramaId={id} />}
        <DownloadNewSwitch dramaId={id} />
      </div>
    </div>
  )
}
