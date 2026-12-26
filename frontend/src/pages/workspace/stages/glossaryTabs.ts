// The Glossary panel's tabs: one level, shared Tabs. Panels stay mounted (hidden) so a run's
// state and an open editor survive a tab switch.
import type { TabInfo } from '../../../components/Tabs'

export type GlossaryTab = 'terms' | 'find' | 'names' | 'retranslate'

export const GLOSSARY_TABS: TabInfo<GlossaryTab>[] = [
  { id: 'terms', label: 'Terms' },
  { id: 'find', label: 'Find terms' },
  { id: 'names', label: 'Names' },
  { id: 'retranslate', label: 'Re-translate' },
]

export const isGlossaryTab = (v: unknown): v is GlossaryTab => GLOSSARY_TABS.some((t) => t.id === v)

// Tabs that became folds inside another tab: a title remembered on one of them opens where it went.
const MOVED_TABS: Record<string, GlossaryTab> = { packs: 'find', instructions: 'terms', replacements: 'terms' }

export const glossaryTabFrom = (v: unknown): GlossaryTab | null =>
  isGlossaryTab(v) ? v : typeof v === 'string' && Object.hasOwn(MOVED_TABS, v) ? MOVED_TABS[v] : null

export function replacementsSummary(count: number | null): string | undefined {
  if (count === null) return undefined
  return count ? `${count} replacement${count === 1 ? '' : 's'}` : 'None yet'
}

export function instructionsSummary(text: string): string {
  const n = text.length
  return text.trim() ? `set, ${n} character${n === 1 ? '' : 's'}` : 'not set'
}

const NEEDS_SERIES = 'Add this title to a series first; the glossary belongs to the series.'

// Shown in place of a tab's content when it has nothing to act on; null when the tab has its own
// content. Find terms has no message: its bar names what each source still needs. Terms has none
// either: the Series banner there already says what a title outside a series can do.
export function emptyTabText(tab: GlossaryTab, ctx: { hasSeries: boolean }): string | null {
  return tab === 'retranslate' && !ctx.hasSeries ? NEEDS_SERIES : null
}
