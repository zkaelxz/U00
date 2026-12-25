// The editor's Remove brush: freehand strokes painted over leftover marks, kept here until Clean sends them.
import { useRef, useState } from 'react'

import type { ScanlateEraseStroke } from '../../types/scanlate'
import { strokePoints } from './editorGeometry'

// Leftover marks are thin; a wide default made one stroke wipe a neighbouring balloon and the art round it.
export const MIN_BRUSH_RADIUS = 4
export const MAX_BRUSH_RADIUS = 40
export const DEFAULT_BRUSH_RADIUS = 6

type Point = { x: number; y: number }

/** `send` saves the strokes and says whether it did; they stay painted when it did not. */
export function useRemoveBrush(pagePoint: (e: React.PointerEvent) => Point | null, busy: boolean, send: (strokes: ScanlateEraseStroke[]) => Promise<boolean>) {
  const [painted, setPainted] = useState<ScanlateEraseStroke[]>([])
  const [inking, setInking] = useState<Point[] | null>(null)
  const inkRef = useRef<Point[] | null>(null)
  const [radius, setRadius] = useState(DEFAULT_BRUSH_RADIUS)
  const [restore, setRestore] = useState(false)
  const [hover, setHover] = useState<Point | null>(null)
  const cancel = () => {
    inkRef.current = null
    setInking(null)
  }
  return {
    painted,
    inking,
    radius,
    setRadius,
    restore,
    setRestore,
    hover,
    leave: () => setHover(null),
    undoStroke: () => setPainted((all) => all.slice(0, -1)),
    clear: () => setPainted([]),
    clean: async () => {
      if (painted.length > 0 && (await send(painted))) setPainted([])
    },
    reset: () => {
      setPainted([])
      setHover(null)
      cancel()
    },
    begin: (e: React.PointerEvent) => {
      const p = pagePoint(e)
      if (!p || busy) return
      e.currentTarget.setPointerCapture(e.pointerId)
      inkRef.current = [p]
      setInking([p])
    },
    move: (e: React.PointerEvent) => {
      const p = pagePoint(e)
      setHover(p)
      if (!inkRef.current || !p) return
      inkRef.current = [...inkRef.current, p]
      setInking(inkRef.current)
    },
    cancel,
    end: () => {
      const points = inkRef.current
      cancel()
      if (points) setPainted((all) => [...all, { r: radius, p: strokePoints(points), ...(restore ? { m: 'restore' as const } : {}) }])
    },
  }
}

export type RemoveBrush = ReturnType<typeof useRemoveBrush>
