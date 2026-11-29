import { useContext, type ReactNode } from 'react'

import { useMediaQuery } from '../../../hooks/useMediaQuery'
import { Section } from '../../../components/Section'
import { readSectionOpen } from '../../../components/sectionStorage'
import { browserStorage } from '../../../hooks/usePersistedState'
import { EXPORT_BLOCK_TITLES, exportBlockStorageKey, type ExportBlockId } from '../exportBlocks'
import { useStage } from '../StageContext'
import { titleKind } from '../titleKind'
import { ExportChoices, ShownExportBlocks } from './ShownExportBlocks'

const PHONE = '(max-width: 640px)'

interface Props {
  id: ExportBlockId
  // The block the page opens when the viewer has not chosen one (openingExportBlock).
  opening: boolean
  // Why the export cannot run yet; shown beside the title while folded, so no block hides a reason.
  reason?: string | null
  // Shown beside the title while folded and nothing blocks the export.
  hint?: string
  children: ReactNode
  // Progress and the finished file. Rendered outside the fold so a running export is never hidden.
  status?: ReactNode
}

// One collapsible export. The blocks share an accordion group, so the last one opened is the one remembered
// open (per title kind) and the page stays short on a phone.
export function ExportBlock({ id, opening, reason, hint, children, status }: Props) {
  const { drama } = useStage()
  const kind = titleKind(drama.media_type, drama.content_mode)
  const title = EXPORT_BLOCK_TITLES[id]
  // A block the viewer left open wins; opening this one as well would leave two open in the accordion.
  const remembered = useContext(ShownExportBlocks).some((b) => readSectionOpen(browserStorage(), exportBlockStorageKey(kind, b), false))
  const choices = useContext(ExportChoices)
  // On a phone two full cards stack into a long page, so Guided keeps only its main choice open and folds the other under a row.
  const phone = useMediaQuery(PHONE)
  if (choices && !(phone && choices.main !== id)) {
    return (
      <div className={`export-block export-choice${choices.main === id ? ' export-choice-main' : ''}`} role="group" aria-label={title}>
        <div className="export-choice-head">
          <h2 className="section-title">{title}</h2>
          {(reason ?? hint) && <span className="section-summary">{reason ?? hint}</span>}
        </div>
        <div className="section-body">{children}</div>
        {status}
      </div>
    )
  }
  return (
    <div className="export-block" role="group" aria-label={title}>
      <Section
        group="export"
        storageKey={exportBlockStorageKey(kind, id)}
        title={title}
        summary={reason ?? hint}
        defaultOpen={opening && !remembered}
      >
        {children}
      </Section>
      {status}
    </div>
  )
}
