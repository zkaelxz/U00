// The reader's side of tapping text left as drawn: which text a tap hit, and the sheet that shows its English.
import { useCallback, useState, type RefObject } from 'react'

import type { ComicRegion, ComicRegionsResponse } from '../../types/comic'
import { LeftTextSheet } from './LeftTextSheet'
import { leftTextAt } from './leftText'

type Loaded = Record<number, ComicRegionsResponse | { error: unknown }>

export function useLeftText(stageRef: RefObject<HTMLElement | null>, pages: Loaded, language: string) {
  const [asked, setAsked] = useState<ComicRegion | null>(null)
  const onTextTap = useCallback((at: { x: number; y: number }) => {
    // With Text on, a line's own box opens the line to edit.
    if (document.elementFromPoint(at.x, at.y)?.closest('.comic-box[data-tappable]')) return false
    const hit = leftTextAt(stageRef.current, at)
    const page = hit && pages[hit.pageId]
    const region = page && !('error' in page) ? page.left_as_drawn?.find((r) => r.idx === hit?.idx) : undefined
    if (region) setAsked(region)
    return !!region
  }, [stageRef, pages])
  const leftTextSheet = asked && <LeftTextSheet region={asked} language={language} onClose={() => setAsked(null)} />
  return { onTextTap, leftTextSheet }
}
