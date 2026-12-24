/** settingsAttention: what the Settings cards say needs a look, counted per section for the section list's badges. */
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'

import { tabOfCard, type SettingsTab } from './settingsIndex'

type Report = (cardId: string, count: number) => void
const ReportContext = createContext<Report>(() => undefined)
export const CardAttentionProvider = ReportContext.Provider

/** For a card: how many things on it need a look now. Hidden sections stay mounted, so a card reports without being opened. */
export function useCardAttention(cardId: string, count: number) {
  const report = useContext(ReportContext)
  useEffect(() => {
    report(cardId, count)
    return () => report(cardId, 0)
  }, [report, cardId, count])
}

/** Only the sections with something to look at. */
export function attentionByTab(counts: Readonly<Record<string, number>>): Partial<Record<SettingsTab, number>> {
  const byTab: Partial<Record<SettingsTab, number>> = {}
  for (const [cardId, count] of Object.entries(counts)) {
    const tab = tabOfCard(cardId)
    if (tab && count > 0) byTab[tab] = (byTab[tab] ?? 0) + count
  }
  return byTab
}

/** For the page: the counts its section list shows, and what the cards report to. */
export function useSettingsAttention() {
  const [counts, setCounts] = useState<Readonly<Record<string, number>>>({})
  const report = useCallback<Report>((cardId, count) => {
    setCounts((cur) => ((cur[cardId] ?? 0) === count ? cur : { ...cur, [cardId]: count }))
  }, [])
  return { byTab: useMemo(() => attentionByTab(counts), [counts]), report }
}
