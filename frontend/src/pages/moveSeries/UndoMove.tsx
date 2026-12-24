import { undoMigration } from '../../api/sources'
import { ButtonLink } from '../../components/Button'
import { ConfirmButton } from '../../components/ConfirmButton'
import { ErrorBanner } from '../../components/ErrorBanner'
import { useAction } from '../../hooks/useAction'
import { browserStorage } from '../../hooks/usePersistedState'
import { routeHref } from '../../router'
import type { MovingSeries, TrackedSeries } from '../../types/sources'
import { undoMoveLastRead } from '../sources/sourceReadLogic'
import { focusOnShow, movedLine, type SeriesKey } from './moveModel'

type Undo = {
  id: number
  // Where the move took the series, and its title.
  to: SeriesKey
  name: string
  onUndone: (tracked: TrackedSeries[]) => void
}

/** "Undo move…": puts a move back on the PC, and this browser's reading place with it. */
export function UndoMove({ id, to, name, onUndone }: Undo) {
  const undo = useAction(async () => {
    const tracked = await undoMigration(id)
    undoMoveLastRead(browserStorage(), to, id)
    onUndone(tracked)
  })
  return (
    <>
      <ConfirmButton label="Undo move…" verb="undo the move of" name={name} tone="primary" busy={undo.busy} onConfirm={() => void undo.run()} />
      <ErrorBanner error={undo.error} onDismiss={undo.clearError} describe={{ serverText: true, conflictAsTitle: true }} />
    </>
  )
}

/** What stands where the review was once a move is made, or was made earlier. */
export function Moved({ kind, site, just = false, link = true, ...undo }: Undo & {
  kind: MovingSeries['kind']
  site: string
  // Made just now: the button that had the focus is gone.
  just?: boolean
  // Off where the series is already open.
  link?: boolean
}) {
  return (
    <div className="move-done" data-testid="move-done">
      <p role="status" tabIndex={-1} ref={just ? focusOnShow : undefined}><strong>{movedLine(kind, site)}</strong></p>
      <div className="actions">
        {link && <ButtonLink variant="primary" href={routeHref({ name: 'sources', open: { ...undo.to, title: undo.name } })}>Open the series</ButtonLink>}
        <UndoMove {...undo} />
      </div>
    </div>
  )
}
