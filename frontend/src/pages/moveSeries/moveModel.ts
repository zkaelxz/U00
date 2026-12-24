// What moving a series to another site shows, and in which words. No React here, so it is unit-tested.
import type { ApiError } from '../../api/client'
import type { BadgeTone } from '../../components/labels'
import type { MigrateCandidate, MovingSeries, SourceMigration, SourceMovePreview, TrackedSeries } from '../../types/sources'

export type SeriesKey = { source: string; series_id: string }

export const sameSeries = (a: SeriesKey | null, b: SeriesKey): boolean => !!a && a.source === b.source && a.series_id === b.series_id

/** The server's own word for why it refused, for the refusals this screen answers itself. */
export const refusalReason = (e: unknown): unknown => ((e as Partial<ApiError> | null)?.details as { reason?: unknown } | null | undefined)?.reason

/** A `ref` that takes the focus, for a line that replaces the button just pressed. Written inline it would run on every render. */
export const focusOnShow = (el: HTMLElement | null) => el?.focus()

const isAre = (n: number) => (n === 1 ? 'is' : 'are')
const itThem = (n: number) => (n === 1 ? 'it' : 'them')

// ---------------------------------------------------------------- why move

/** Why a tracked series may need another site, or null when nothing is wrong. */
export function siteTrouble(t: Pick<TrackedSeries, 'site_trouble' | 'silent_since'>, site: string): string | null {
  switch (t.site_trouble) {
    case 'removed':
      return `Baihe no longer supports ${site}.`
    case 'silent':
      return t.silent_since ? `${site} hasn't answered since ${new Date(t.silent_since * 1000).toLocaleDateString(undefined, { dateStyle: 'medium' })}.` : `${site} isn't answering.`
    case 'unreadable':
      return `${site} answers, but the last check couldn't read this series there.`
    default:
      return null
  }
}

// ---------------------------------------------------------------- find and pick

export const TIERS: Record<MigrateCandidate['tier'], { label: string; tone: BadgeTone }> = {
  strong: { label: 'Strong match', tone: 'ok' },
  possible: { label: 'Possible match', tone: 'info' },
  weak: { label: 'Weak match', tone: 'neutral' },
}

/** The matches worth showing first and the ones to fold away, both in the server's order. */
export function splitMatches(candidates: MigrateCandidate[]): { close: MigrateCandidate[]; weaker: MigrateCandidate[] } {
  return { close: candidates.filter((c) => c.tier !== 'weak'), weaker: candidates.filter((c) => c.tier === 'weak') }
}

/** The name to send with a search: none while the box holds the series' own, so every name stored for it is used. */
export function typedName(box: string, own: string): string | undefined {
  const name = box.trim()
  return name && name !== own.trim() ? name : undefined
}

export function matchesLine(close: number, unanswered: number, cancelled: boolean): string {
  if (close > 0) return `${close} close match${close === 1 ? '' : 'es'}${cancelled ? ' before you cancelled' : ''}`
  if (cancelled) return 'Stopped before a close match came back.'
  return unanswered > 0 ? 'No close match on the sites that answered.' : 'No site has a close match.'
}

// ---------------------------------------------------------------- review

type Titled = { title: string }
export type ReviewList = { id: string; text: string; items: Titled[] }

/** The chapters of a review in lists, each with what a move does to them. Only the matches are listed when empty.
 * A phone keeps no chapters, so there is nothing of them to stay ('phone'). */
export function reviewLists(p: { matched: Titled[]; only_old: Titled[]; new: Titled[] }, kind: MovingSeries['kind'] | 'phone', oldSite: string, site: string): ReviewList[] {
  const [match, old, fresh] = [p.matched.length, p.only_old.length, p.new.length]
  const stays = kind === 'phone' ? '' : match === 1 ? ' and stays as it is' : ' and stay as they are'
  return [
    { id: 'matched', items: p.matched, text: match === 0 ? 'No chapter matches.' : `${match} chapter${match === 1 ? ' matches' : 's match'}${stays}.` },
    {
      id: 'only_old', items: p.only_old,
      text: kind === 'saved'
        ? `${old} ${isAre(old)} only in your folder and stay${old === 1 ? 's' : ''} there.`
        : `${old} ${isAre(old)} only on ${oldSite}.${kind === 'tracked' ? ` What you have of ${itThem(old)} stays.` : ''}`,
    },
    {
      id: 'new', items: p.new,
      text: `${fresh} ${isAre(fresh)} new on ${site}.${kind === 'saved' ? ` You can save ${itThem(fresh)} from its page after this.` : ''}`,
    },
  ].filter((l) => l.id === 'matched' || l.items.length > 0)
}

/** What to do with the chapters only the new site lists. A saved folder announces nothing, so it has no choice to make. */
export function newChapterChoice(fresh: number): { legend: string; announce: string; seen: string } {
  return {
    legend: fresh === 1 ? 'The new chapter' : `The ${fresh} new chapters`,
    announce: `Announce ${itThem(fresh)} at the next check, and import or save ${itThem(fresh)} if that is on`,
    seen: `Mark ${itThem(fresh)} as already seen`,
  }
}

/** Where chapters saved from the new site go. That they go to a folder of their own is one of the preview's warnings. */
export function folderLine(p: SourceMovePreview, kind: MovingSeries['kind']): string | null {
  if (p.save_folder !== 'adopt') return null
  // For a tracked series the lists count the title's chapters, which are not all files.
  return `New chapters will be saved next to ${kind === 'saved' ? `the ${p.matched.length + p.only_old.length}` : 'the ones'} you already have.`
}

export const staysBehind = (kind: MovingSeries['kind']): string =>
  kind === 'saved'
    ? 'No file is moved or renamed, and nothing is downloaded now.'
    : 'Nothing is deleted. Two things do not move: your place in the series on other devices, and notices of new chapters you have not opened.'

export const movedLine = (kind: MovingSeries['kind'], site: string): string =>
  kind === 'saved' ? `New chapters from ${site} are now saved here.` : `Moved to ${site}.`

// ---------------------------------------------------------------- undo

/** The move that brought a tracked series to this site, while it can still be undone. */
export const cameBy = (moves: SourceMigration[], t: SeriesKey): SourceMigration | undefined =>
  moves.find((m) => m.can_undo && m.kind === 'tracked' && m.new_source === t.source && m.new_series_id === t.series_id)

/** The move that sent a series on from here, while it can still be undone. */
export const leftBy = (moves: SourceMigration[], from: MovingSeries): SourceMigration | undefined =>
  moves.find((m) => m.can_undo && m.kind === from.kind && m.old_source === from.source && m.old_series_id === from.series_id)
