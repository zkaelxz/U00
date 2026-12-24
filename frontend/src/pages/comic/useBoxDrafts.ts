/* What is typed in the comic editor's text boxes and not applied yet, kept by box so moving a box, working on another one or a refused write never drops it. */
import { useState } from 'react'

import type { ScanlateRegion } from '../../types/scanlate'
import { draftDirty, draftOf, type BoxDraft, type Draft } from './editorState'

// Only the changed fields, by box id: the rest follow the page, which every write moves on.
export type Typed = ReadonlyMap<number, Partial<Draft>>

export const draftFor = (typed: Typed, region: ScanlateRegion): Draft => ({ ...draftOf(region), ...typed.get(region.id) })

function keep(typed: Typed, id: number, fields: Partial<Draft>, unless: Draft): Typed {
  const left = Object.entries(fields).filter(([k, v]) => v !== unless[k as keyof Draft])
  const next = new Map(typed)
  if (left.length > 0) next.set(id, Object.fromEntries(left))
  else next.delete(id)
  return next
}

/** A field put back to what the page holds counts as untouched, so a later Undo or redo shows in it. */
export const typeInto = (typed: Typed, region: ScanlateRegion, patch: Partial<Draft>): Typed =>
  keep(typed, region.id, { ...typed.get(region.id), ...patch }, draftOf(region))

/** Drops what a write carried; what was typed while it ran stays. */
export const forgetSent = (typed: Typed, { id, draft }: BoxDraft): Typed => keep(typed, id, typed.get(id) ?? {}, draft)

export interface NumberedDraft extends BoxDraft {
  // The number the box shows on the picture.
  number: number
}

const numbered = (typed: Typed, regions: ScanlateRegion[]): NumberedDraft[] =>
  regions.map((r, i) => ({ id: r.id, number: i + 1, draft: draftFor(typed, r) }))

/** The page's boxes with something Apply has not saved. An untouched box never counts, whatever odd values it holds. */
export const unappliedIn = (typed: Typed, regions: ScanlateRegion[]): NumberedDraft[] =>
  numbered(typed, regions).filter((b, i) => typed.has(b.id) && draftDirty(regions[i], b.draft))

export function useBoxDrafts(regions: ScanlateRegion[], selectedId: number | null) {
  const [typed, setTyped] = useState<Typed>(new Map())
  // The kind a box's English was made for, by box id, kept from the first change of it until the box is translated again.
  const [translatedAs, setTranslatedAs] = useState<ReadonlyMap<number, string>>(new Map())
  const selected = regions.find((r) => r.id === selectedId)
  const current = numbered(typed, regions).find((b) => b.id === selectedId) ?? null
  const madeFor = current && translatedAs.get(current.id)
  return {
    current,
    // A box with no original has nothing to translate again.
    kindChanged: !!current && !!madeFor && madeFor !== current.draft.kind && current.draft.source.trim() !== '',
    unapplied: unappliedIn(typed, regions),
    setDraft: (patch: Partial<Draft>) => {
      if (!selected) return
      setTyped((t) => typeInto(t, selected, patch))
      if (patch.kind) setTranslatedAs((m) => (m.has(selected.id) ? m : new Map(m).set(selected.id, selected.kind)))
    },
    forget: (boxes: BoxDraft[]) => setTyped((t) => boxes.reduce(forgetSent, t)),
    retranslated: (id: number) => setTranslatedAs((m) => new Map([...m].filter(([box]) => box !== id))),
  }
}
