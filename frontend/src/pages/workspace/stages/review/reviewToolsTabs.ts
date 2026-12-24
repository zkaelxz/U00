import { readPref, writePref } from '../../../../hooks/usePersistedState'
import { sectionStorageKey, writeSectionOpen, type StorageLike } from '../../../../components/sectionStorage'

// The Review tools panel under the line list: one tab level of groups named by
// purpose. A deep link names a group ("#/drama/3/review?tools=problems").
export type ReviewToolsGroup = 'problems' | 'change' | 'records' | 'finish'

// The tabs show the short label (the column fits four tabs on one row only with them); the label stays the accessible name.
export const REVIEW_TOOLS_GROUPS: { id: ReviewToolsGroup; label: string; short?: string }[] = [
  { id: 'problems', label: 'Look for problems', short: 'Problems' },
  { id: 'change', label: 'Change many lines', short: 'Change' },
  { id: 'records', label: 'Records' },
  { id: 'finish', label: 'Finish' },
]

// Look for problems' badge is Coverage's count, named apart from the lines' Need a look and Flagged counts.
export const coverageNotesUnit = (n: number) =>
  n === 1 ? { shown: 'note', spoken: 'coverage note' } : { shown: 'notes', spoken: 'coverage notes' }

// The tools sit in a column beside the lines from this width; review.css's inspector rules use the same 1100px.
export const TOOLS_BESIDE_LINES = '(min-width: 1100px)'

// A tab another part of the stage can put first in the row (the check queue's open line). It is never a
// remembered tab and no link names it, so it lives beside the groups rather than among them.
export const LINE_TAB = 'line'
export const LINE_TAB_LABEL = 'This line'
// The same for the last tab of Simple's lines in a series (the title page and the Check step's page): the series' episodes.
export const EPISODES_TAB = 'episodes'
export const EPISODES_TAB_LABEL = 'Episodes'
export type ToolsTab = ReviewToolsGroup | typeof LINE_TAB | typeof EPISODES_TAB

/**
 * Whether the line tab is the open one after a render: it opens each time it is offered anew, unless the address
 * names a tools group; otherwise it stays as last picked. A tab that is no longer offered is never open.
 */
export function lineTabOpen(was: { offered: boolean; open: boolean }, offered: boolean, linked: boolean): boolean {
  if (!offered) return false
  if (!was.offered) return !linked
  return was.open
}

/** Only a group is remembered as the title's last tab; the line tab comes and goes with the queue, and Episodes with the page. */
export const remembersTab = (tab: ToolsTab): tab is ReviewToolsGroup => tab !== LINE_TAB && tab !== EPISODES_TAB

/** The open tab: This line while it is open (it opens over Episodes when a card opens), then Episodes while picked, else the group. */
export function activeToolsTab(group: ReviewToolsGroup, line: boolean, episodes: boolean): ToolsTab {
  if (line) return LINE_TAB
  return episodes ? EPISODES_TAB : group
}

export type ReviewTool =
  | 'checks' | 'flags' | 'coverage' | 'compareTranscription' | 'audioTags'
  | 'findReplace' | 'fixFlagged' | 'retranslate' | 'threeRun' | 'structure' | 'resplit' | 'merge' | 'shorten' | 'cleanup' | 'retime' | 'retranscribe' | 'voices'
  | 'records' | 'versionsAndNotes' | 'style'
  | 'burnPreview' | 'markReviewed'

// Every tool once, in the order its group shows it. `simple` marks the tools a
// reviewer uses every time: Simple shows only those, and only the groups that hold one.
export const REVIEW_TOOLS: { id: ReviewTool; group: ReviewToolsGroup; simple?: true }[] = [
  { id: 'checks', group: 'problems', simple: true },
  { id: 'flags', group: 'problems', simple: true },
  { id: 'coverage', group: 'problems' },
  { id: 'compareTranscription', group: 'problems' },
  { id: 'audioTags', group: 'problems' },
  // Change many lines: most used first.
  { id: 'findReplace', group: 'change' },
  { id: 'fixFlagged', group: 'change', simple: true },
  { id: 'retranslate', group: 'change' },
  { id: 'shorten', group: 'change' },
  { id: 'cleanup', group: 'change' },
  { id: 'merge', group: 'change' },
  { id: 'resplit', group: 'change' },
  { id: 'retime', group: 'change' },
  { id: 'retranscribe', group: 'change' },
  { id: 'threeRun', group: 'change' },
  { id: 'structure', group: 'change' },
  { id: 'voices', group: 'change', simple: true },
  { id: 'records', group: 'records' },
  { id: 'versionsAndNotes', group: 'records' },
  { id: 'style', group: 'records' },
  { id: 'burnPreview', group: 'finish' },
  { id: 'markReviewed', group: 'finish', simple: true },
]

// `added`: tools a button on the page asked for (Transcribe this gap needs Re-transcribe), shown in Simple too.
export const shownTools = (simple: boolean, added: ReadonlySet<ReviewTool> = new Set()) =>
  REVIEW_TOOLS.filter((t) => !simple || t.simple || added.has(t.id))

export const shownGroups = (simple: boolean, added: ReadonlySet<ReviewTool> = new Set()) => {
  const tools = shownTools(simple, added)
  return REVIEW_TOOLS_GROUPS.filter((g) => tools.some((t) => t.group === g.id))
}

export const groupOfTool = (tool: ReviewTool): ReviewToolsGroup => REVIEW_TOOLS.find((t) => t.id === tool)!.group

// Change many lines holds a dozen folds: one open at a time keeps the column about a screen tall.
export const CHANGE_FOLDS = 'review-tools-change'

export const isReviewToolsGroup = (v: unknown): v is ReviewToolsGroup => REVIEW_TOOLS_GROUPS.some((g) => g.id === v)

// The seven tabs before the tools were grouped by purpose: links, bookmarks and
// remembered choices still name them, so each opens the group that now holds
// that tab's first tool.
const OLD_TAB_GROUP: Record<string, ReviewToolsGroup> = {
  check: 'problems',
  fix: 'change',
  coverage: 'problems',
  voices: 'change',
  restructure: 'change',
  history: 'records',
  extras: 'problems',
}

export function asReviewToolsGroup(v: unknown): ReviewToolsGroup | null {
  if (isReviewToolsGroup(v)) return v
  return typeof v === 'string' && Object.hasOwn(OLD_TAB_GROUP, v) ? OLD_TAB_GROUP[v] : null
}

// A finished comparison's link from before the grouping was "?tools=history&focus=compare";
// Compare transcription is no longer with the records, so the focus decides the group.
export function reviewToolsGroupForLink(tools: string | null, focus: string | null): ReviewToolsGroup | null {
  const group = asReviewToolsGroup(tools)
  // Listen's Change voice link names only the focus: Voices is in the group Change many lines.
  if (focus === 'voices') return groupOfTool('voices')
  return group && focus === 'compare' ? groupOfTool('compareTranscription') : group
}

// The card that opens the first time a group is shown; the rest start closed. A
// card that only holds a button row is not a fold, so it is never listed here.
// Change many lines and Records have none: each holds enough tools that any one
// opened first would push the rest off the screen.
export const FIRST_CARD: Record<ReviewToolsGroup, string | null> = {
  problems: 'review.consistency',
  change: null,
  records: null,
  finish: 'review.aiExtras.burn',
}

const tabPrefKey = (dramaId: number) => `review.tools.tab.${dramaId}`
const addedPrefKey = (dramaId: number) => `review.tools.added.${dramaId}`

// Kept per title so a run left before Apply can still be reached in Simple on the next visit.
export function readAddedTools(storage: StorageLike | null, dramaId: number): ReadonlySet<ReviewTool> {
  const saved = readPref<unknown>(storage, addedPrefKey(dramaId), [])
  return new Set(Array.isArray(saved) ? REVIEW_TOOLS.filter((t) => saved.includes(t.id)).map((t) => t.id) : [])
}

export function writeAddedTools(storage: StorageLike | null, dramaId: number, tools: ReadonlySet<ReviewTool>): void {
  writePref(storage, addedPrefKey(dramaId), [...tools])
}
const seededPrefKey = (group: ReviewToolsGroup) => `review.tools.seeded.${group}`

export function readLastTab(storage: StorageLike | null, dramaId: number): ReviewToolsGroup {
  return asReviewToolsGroup(readPref<string>(storage, tabPrefKey(dramaId), 'problems')) ?? 'problems'
}

export function writeLastTab(storage: StorageLike | null, dramaId: number, group: ReviewToolsGroup): void {
  writePref(storage, tabPrefKey(dramaId), group)
}

// Opens the group's first card once per browser, before its sections mount, so
// the viewer's own later open/close choice is what Section remembers. A card
// the viewer already set either way is left alone.
export function seedFirstCard(storage: StorageLike | null, group: ReviewToolsGroup): void {
  const card = FIRST_CARD[group]
  if (!storage || !card || readPref(storage, seededPrefKey(group), false)) return
  try {
    if (storage.getItem(sectionStorageKey(card)) === null) writeSectionOpen(storage, card, true)
  } catch {
    return
  }
  writePref(storage, seededPrefKey(group), true)
}
