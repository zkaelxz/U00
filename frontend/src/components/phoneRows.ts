/** phoneRows: the phone's list of a page's sections (Tabs.tsx draws it): where its headings go, and its badges in words. */
import type { TabInfo } from './Tabs'

/** What a badge says where no tooltip can explain a bare number: "2 to look at", or "3 notes" when the tab names what it counts. */
export function badgeWords(t: Pick<TabInfo, 'attention' | 'attentionUnit'>): string | null {
  return t.attention ? `${t.attention} ${t.attentionUnit?.shown ?? 'to look at'}` : null
}

/** One row per tab; `heading` is set on the first of each run that shares a group. */
export function phoneRows<T extends string>(tabs: readonly TabInfo<T>[]): { tab: TabInfo<T>; heading: string | null }[] {
  return tabs.map((tab, i) => ({ tab, heading: tab.group && tab.group !== tabs[i - 1]?.group ? tab.group : null }))
}
