// Pure helpers for the Library admin UI (selection, result lines, sizes).
import type { DramaSummary } from '../../api/types'
import { isTerminalStatus, type JobRecord, type JobLike } from '../../types/jobs'
import type { QueueBulkAdded } from '../../types/queue'
import type {
  LibraryBulkDeleteResult,
  LibraryBulkItem,
  LibraryBulkResult,
  LibraryBulkTranslateSkip,
  LibraryStorageCleanResult,
  LibraryStorageScan,
} from '../../types/libraryAdmin'
import { statusLabel, tagLabel } from '../../labels'
import { deleteNotice } from '../libraryForm'

// services/library_admin_service.MAX_BULK_IDS.
export const MAX_SELECTION = 500

type Named = Pick<DramaSummary, 'id' | 'title_en' | 'title_zh'>
export const titleOf = (d: Named) => d.title_en || d.title_zh || `#${d.id}`

export function toggleLibraryId(selected: ReadonlySet<number>, id: number): Set<number> {
  const next = new Set(selected)
  if (next.has(id)) next.delete(id)
  else if (next.size < MAX_SELECTION) next.add(id)
  return next
}

/**
 * A Shift-click: every title from the last one picked (`anchorId`) to `id`, both included, takes the anchor's state, so an
 * unchecked anchor clears the range. `visible` is what is on screen, so a folded group's titles are never touched. Adding
 * stops at the cap, nearest the anchor first. With no anchor on screen, or nothing selected (when the range could only
 * clear nothing), it is an ordinary click.
 */
export function selectRange(
  selected: ReadonlySet<number>, visible: readonly Pick<DramaSummary, 'id'>[], anchorId: number | null, id: number,
): Set<number> {
  const from = visible.findIndex((d) => d.id === anchorId)
  const to = visible.findIndex((d) => d.id === id)
  if (from < 0 || to < 0 || !selected.size) return toggleLibraryId(selected, id)
  const range = visible.slice(Math.min(from, to), Math.max(from, to) + 1).map((d) => d.id)
  if (from > to) range.reverse()
  const next = new Set(selected)
  const add = selected.has(range[0])
  for (const x of range) {
    if (!add) next.delete(x)
    else if (next.size < MAX_SELECTION) next.add(x)
  }
  return next
}

/** The titles on screen, in display order: every group that is not collapsed (an ungrouped list has no header to collapse). */
export function visibleTitles<T>(groups: readonly { key: string; label: string; items: T[] }[], collapsed: ReadonlySet<string>): T[] {
  return groups.filter((g) => !g.label || !collapsed.has(g.key)).flatMap((g) => g.items)
}

/** Whether every one of `list` (up to the cap) is selected. */
export const allSelected = (selected: ReadonlySet<number>, list: readonly Pick<DramaSummary, 'id'>[]) =>
  list.length > 0 && list.slice(0, MAX_SELECTION).every((d) => selected.has(d.id))

/** A group's (or the whole list's) select-all: clears just those rows when all are selected, else adds them in display order up to the cap. */
export function selectIds(selected: ReadonlySet<number>, list: readonly Pick<DramaSummary, 'id'>[]): Set<number> {
  const next = new Set(selected)
  if (allSelected(selected, list)) {
    for (const d of list) next.delete(d.id)
    return next
  }
  for (const d of list) {
    if (next.size >= MAX_SELECTION) break
    next.add(d.id)
  }
  return next
}

/** "Select all visible": the first MAX_SELECTION visible ids; capped says some were left out. */
export function selectAllVisible(visible: readonly Pick<DramaSummary, 'id'>[]): { ids: Set<number>; capped: boolean } {
  return {
    ids: new Set(visible.slice(0, MAX_SELECTION).map((d) => d.id)),
    capped: visible.length > MAX_SELECTION,
  }
}

/** Drop selected ids that are no longer in the (reloaded) list. Same set back when nothing changed. */
export function pruneSelection(selected: Set<number>, items: readonly Pick<DramaSummary, 'id'>[]): Set<number> {
  const present = new Set(items.map((d) => d.id))
  const kept = [...selected].filter((id) => present.has(id))
  return kept.length === selected.size ? selected : new Set(kept)
}

export function selectedItems<T extends Pick<DramaSummary, 'id'>>(items: readonly T[], selected: ReadonlySet<number>): T[] {
  return items.filter((d) => selected.has(d.id))
}

// Bulk translate only takes dramas whose status is "aligned".
export const translatableIds = (items: readonly Pick<DramaSummary, 'id' | 'status'>[]) =>
  items.filter((d) => d.status === 'aligned').map((d) => d.id)

const EXPORTABLE = ['translated', 'dubbed', 'exported']
export const exportableIds = (items: readonly Pick<DramaSummary, 'id' | 'status'>[]) =>
  items.filter((d) => EXPORTABLE.includes(d.status ?? '')).map((d) => d.id)

/** Count of translated/dubbed/exported dramas from the stats' by_status. */
export const exportableCount = (byStatus: Record<string, number> | undefined) =>
  EXPORTABLE.reduce((n, s) => n + (byStatus?.[s] ?? 0), 0)

// Each finishes DisabledReason's "Still needed: …", with a status named as the Status menu names it.
export const TRANSLATE_NEEDS = `a selected title with status ${statusLabel('aligned')}.`
export const EXPORT_NEEDS = `a selected title with status ${new Intl.ListFormat('en-GB', { type: 'disjunction' }).format(EXPORTABLE.map(statusLabel))}.`
// Originals can be many GB; the finished zip's size shows before the download link.
export const ORIGINALS_LABEL = 'With originals'
export const ORIGINALS_HELP = 'Also zip the original video, audio, novel text and page scans (large).'

const titles = (n: number) => `${n} title${n === 1 ? '' : 's'}`

/** The narrow bar's sheet of actions. */
export const actionsTitle = (n: number) => `Actions for ${titles(n)}`

/** A pick in the bar's Status… (a status) or Lists… ("add:Favorite") menu, as the question asked before it applies. */
export function changeQuestion(menu: 'status' | 'lists', pick: string, n: number): string {
  if (menu === 'status') return `Set ${titles(n)} to ${statusLabel(pick)}?`
  const [action, tag] = pick.split(':')
  return action === 'add' ? `Add ${titles(n)} to ${tagLabel(tag)}?` : `Remove ${titles(n)} from ${tagLabel(tag)}?`
}

const ERROR_WORDS: Record<string, string> = {
  not_found: 'not found',
  job_running: 'a job is running',
  upload_running: 'an upload is in progress',
  delete_failed: 'could not be deleted',
  not_translated: 'not translated yet',
  not_aligned: 'not aligned',
  engine_changed: 'its engine changed',
  price_unknown: "its engine's price isn't known, so it must be started by hand",
  no_server: "its engine's server isn't set up",
  not_allowed: 'not yours to move',
  conflict: 'refused by that series',
  confirm_share: 'private and not moved',
}
const reasonText = (code: string | null | undefined) => ERROR_WORDS[code ?? ''] ?? 'failed'

type Names = (id: number) => string

/** "Updated 3." or "2 updated, 1 not found." */
export function describeBulkResult(r: LibraryBulkResult): string {
  const failed = r.results.filter((x) => !x.ok)
  if (!failed.length) return `Updated ${r.updated}.`
  const counts = new Map<string, number>()
  for (const x of failed) counts.set(reasonText(x.error), (counts.get(reasonText(x.error)) ?? 0) + 1)
  return `${r.updated} updated, ${[...counts].map(([why, n]) => `${n} ${why}`).join(', ')}.`
}

/** Asked before private titles join a series everyone sees; the server leaves them where they are until then. */
export const shareQuestion = (ids: readonly number[], names: Names): string =>
  ids.length === 1
    ? `“${names(ids[0])}” is private. Adding it to a shared series lets everyone see it.`
    : `${ids.length} of these titles are private. Adding them to a shared series lets everyone see them.`

function skippedList(items: { id: number; why: string }[], names: Names): string {
  return items.map((x) => `${names(x.id)} (${x.why})`).join(', ')
}

/** "Deleted 2. Skipped: Title (a job is running)." plus any left-behind-files warnings. */
export function describeDeleteResult(r: LibraryBulkDeleteResult, names: Names): string {
  const skipped = r.results.filter((x) => !x.ok).map((x) => ({ id: x.drama_id, why: reasonText(x.error) }))
  const warnings = r.results
    .filter((x) => x.ok)
    .map((x: LibraryBulkItem) => deleteNotice({ deleted: true, drama_id: x.drama_id, warning: x.warning }))
    .filter(Boolean)
  return [
    `Deleted ${r.deleted}.`,
    skipped.length ? `Skipped: ${skippedList(skipped, names)}.` : '',
    ...warnings,
  ].filter(Boolean).join(' ')
}

/** "1 skipped: not aligned (Title)" or null. */
export function describeTranslateSkips(skips: readonly LibraryBulkTranslateSkip[], names: Names): string | null {
  if (!skips.length) return null
  const parts = skips.map((s) => `${reasonText(s.reason)} (${names(s.drama_id)})`)
  return `${skips.length} skipped: ${parts.join(', ')}`
}

/** "Added 2, skipped 1: Title (reason)." */
export function describeQueueAdd(r: Pick<QueueBulkAdded, 'added' | 'skipped'>, names: Names): string {
  if (!r.skipped.length) return `Added ${r.added.length}.`
  const list = skippedList(r.skipped.map((x) => ({ id: x.drama_id, why: x.reason.replace(/\.$/, '') })), names)
  return `Added ${r.added.length}, skipped ${r.skipped.length}: ${list}.`
}

/**
 * The finished bulk-translate job leaves titles whose engine has no key untouched; without this line the run just looks like it did nothing. Null when none were skipped.
 */
export function describeNoKeySkips(result: JobRecord['result'] | undefined, names: Names): string | null {
  const bulk = result?.bulk as { skipped?: { no_key?: { count?: number; drama_ids?: unknown[] } } } | undefined
  const entry = bulk?.skipped?.no_key
  const count = entry?.count ?? 0
  if (count <= 0) return null
  const shown = (entry?.drama_ids ?? []).filter((x): x is number => typeof x === 'number').slice(0, 3).map(names)
  const more = count > shown.length ? ` and ${count - shown.length} more` : ''
  return `${count} title${count === 1 ? ' was' : 's were'} not translated: no key or server set up for ${count === 1 ? 'its' : 'their'} engine${shown.length ? ` (${shown.join(', ')}${more})` : ''}.`
}

/** Decimal units, one decimal from KB up: "48.2 GB", "512 B". */
export function formatDecimalBytes(n: number): string {
  if (!Number.isFinite(n) || n < 1000) return `${Math.max(0, Math.round(n || 0))} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let v = n
  let i = -1
  while (v >= 1000 && i < units.length - 1) {
    v /= 1000
    i += 1
  }
  return `${v.toFixed(1)} ${units[i]}`
}

/** "Library 48.2 GB · 3.1 GB reclaimable · this preset frees 2.4 GB" */
export const describeScan = (s: LibraryStorageScan) =>
  `Library ${formatDecimalBytes(s.total_bytes)} · ${formatDecimalBytes(s.reclaimable_bytes)} reclaimable · ` +
  `this preset frees ${formatDecimalBytes(s.would_free_bytes)}`

/** "Freed 2.3 GB. 1 drama skipped (job running)." */
export function describeClean(r: LibraryStorageCleanResult): string {
  const skipped = r.results.filter((x) => !x.ok)
  const running = skipped.filter((x) => x.error === 'job_running').length
  const other = skipped.length - running
  return [
    `Freed ${formatDecimalBytes(r.freed_bytes)}.`,
    running ? `${running} title${running === 1 ? '' : 's'} skipped (job running).` : '',
    other ? `${other} title${other === 1 ? '' : 's'} could not be cleaned.` : '',
  ].filter(Boolean).join(' ')
}

/** Any job queued or running (restore waits for all of them). */
export const anyJobActive = (jobs: readonly JobLike<'status'>[]) =>
  jobs.some((j) => !isTerminalStatus(j.status))

/** "40%" from a 0..1 progress, or '' when unknown. */
export const adminPercent = (p: number | null | undefined) =>
  p == null ? '' : `${Math.round(Math.min(Math.max(p, 0), 1) * 100)}%`

/** Asked before a bulk move; an empty target takes the titles out of their series. */
export function seriesQuestion(target: string, n: number): string {
  return target === ''
    ? `Take ${titles(n)} out of their series? Their glossaries stop being shared with it.`
    : `Move ${titles(n)} into ${target}? They take the series' defaults for settings left blank, and moving them out again does not undo that.`
}
