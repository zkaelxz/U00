/* State of the editor's Preview text: where the server would set each line, fetched again for every page revision. */
import { useRef, useState } from 'react'

import { scanlateApi } from '../../api/scanlate'
import { useCancellableEffect } from '../../hooks/useCancellableEffect'
import type { ScanlateLayoutPreview } from '../../types/scanlate'

export type TextPreview = {
  on: boolean
  /** The last layout of this page; one revision behind while the next is worked out. */
  layout: ScanlateLayoutPreview | null
  loading: boolean
  error: unknown
  setOn: (on: boolean) => void
}

/** `rev` is null while the page loads; `blocked` turns the preview off, since typed text the server has not got is not in it. */
export function useTextPreview(id: number, pageId: number | null, rev: number | null, blocked: boolean): TextPreview {
  const [wanted, setWanted] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [got, setGot] = useState<{ rev: number; layout: ScanlateLayoutPreview } | null>(null)
  // One request at a time: the server refuses a burst, and quick edits make every answer but the last useless.
  const last = useRef<Promise<unknown>>(Promise.resolve())
  if (wanted && blocked) setWanted(false)
  useCancellableEffect((cancelled) => {
    if (!wanted || pageId === null || rev === null) return
    last.current = last.current.then(async () => {
      if (cancelled()) return
      try {
        const layout = await scanlateApi.layoutPreview(id, pageId)
        if (!cancelled()) setGot({ rev, layout })
      } catch (e) {
        if (cancelled()) return
        setError(e)
        setWanted(false)
      }
    })
  }, [wanted, id, pageId, rev])
  const setOn = (on: boolean) => {
    setError(null)
    setGot(null)
    setWanted(on)
  }
  const layout = wanted && got && got.layout.page_id === pageId ? got.layout : null
  return { on: wanted, layout, loading: wanted && (layout === null || got?.rev !== rev), error, setOn }
}
