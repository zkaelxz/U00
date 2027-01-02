// The Translate an area tool as the player's extra control.
import { useMemo, type ReactNode, type RefObject } from 'react'

import { AreaTool } from './AreaCard'

/** The tool for the player's controls, or undefined where there is nothing to read. Stable, so the memoised player is not redrawn by every tick of the clock. */
export function useAreaTool(id: number, boxRef: RefObject<HTMLElement | null>, available: boolean, canRead: boolean): ReactNode {
  return useMemo(() => (available ? <AreaTool id={id} boxRef={boxRef} canRead={canRead} /> : undefined), [id, boxRef, available, canRead])
}
