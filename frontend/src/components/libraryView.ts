// Pure helpers for the Library page's cards and Continue shelf (kept out of
// the component files so React fast refresh stays happy).

import { createContext } from 'react'

import { pluralLocale, visibleTags } from '../labels'
import { isComicType } from '../pages/comic/comicLogic'
import { checkActionLabel } from '../pages/workspace/stepModel'
import { titleKind } from '../pages/workspace/titleKind'
import { routeHref } from '../router'

type Titled = { title_en: string | null; title_zh: string | null }

/** Display name: English title, else original, else "#id". */
export const dramaName = (d: Titled & { id?: number }) => d.title_en || d.title_zh || `#${d.id ?? ''}`

const CJK = /[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]/

// No stage by default: the workspace opens on the drama's current stage.
export const workspaceHref = (id: number, stage: string | null = null) => routeHref({ name: 'drama', id, stage })
/** Review searched for the same words, as the top-bar search opens a line: Review has no line-jump URL. */
export const lineHitHref = (dramaId: number, term: string) => routeHref({ name: 'drama', id: dramaId, stage: 'review', find: term })
export const readHref = (d: { id: number; media_type: string | null }) =>
  routeHref({ name: isComicType(d.media_type) ? 'comic' : 'read', id: d.id, page: null })

type Kinded = { id: number; media_type: string | null; content_mode?: string | null; original_media?: 'video' | 'audio' | null }

/** How a title is taken in: Watch a video title, Listen to an audio title, Read a novel or comic. A title with no media
 *  type (one added from a link) goes by what it has to play, else it is Read. */
export function readVerb(d: Omit<Kinded, 'id'>): 'Watch' | 'Listen' | 'Read' {
  const kind = titleKind(d.media_type, d.content_mode)
  if (kind === 'video') return 'Watch'
  if (kind === 'audio') return 'Listen'
  if (kind === 'subtitle') return d.original_media === 'video' ? 'Watch' : d.original_media === 'audio' ? 'Listen' : 'Read'
  return 'Read'
}

/** A card's link for taking the title in, named by `readVerb`, or Continue once the title has a saved reading place.
 *  Watch and Listen open the Watch page; Read and Continue open the Reader, where the reading place is kept. */
export function readAction(d: Kinded, continuing = false): { label: string; href: string } {
  const verb = readVerb(d)
  // A title with something to play keeps Watch or Listen even with a saved reading place: one press of Read saves a
  // place, and Continue would then hide the only way to the player from the card.
  const label = continuing && verb === 'Read' ? 'Continue' : verb
  const watch = verb !== 'Read'
  return { label, href: watch ? routeHref({ name: 'watch', id: d.id }) : readHref(d) }
}

/** A History row's Resume link. The history list carries no media type, so it comes from the library list; a title missing
 *  from that list (still loading, or deleted) falls back to the text reader. */
export function historyAction(dramaId: number, kinds: ReadonlyMap<number, { media_type: string | null; content_mode: string | null; original_media?: 'video' | 'audio' | null }>) {
  const kind = kinds.get(dramaId)
  return readAction({ id: dramaId, media_type: kind?.media_type ?? null, content_mode: kind?.content_mode ?? null, original_media: kind?.original_media })
}

/** Text for a card's title tile: the first CJK character of the original
 *  title, else up to two initials of the English title, else "?". */
export function tileText(d: Titled): string {
  const cjk = (d.title_zh ?? '').match(CJK)
  if (cjk) return cjk[0]
  const words = (d.title_en || d.title_zh || '').match(/[\p{L}\p{N}]+/gu) ?? []
  const initials = words.slice(0, 2).map((w) => w[0].toUpperCase()).join('')
  return initials || '?'
}

/** One of six tile tints, stable per drama. */
export const tileHue = (id: number) => `tile-h${Math.abs(id) % 6}`

/** Up to `max` tags plus how many more there are. */
export function shownTags(all: string[], max = 2): { shown: string[]; more: number } {
  const tags = visibleTags(all)
  return { shown: tags.slice(0, max), more: Math.max(0, tags.length - max) }
}

// The API stores naive UTC timestamps (datetime.utcnow().isoformat()).
export const parseTime = (iso: string | null | undefined): number => {
  if (!iso) return 0
  const t = Date.parse(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`)
  return Number.isNaN(t) ? 0 : t
}

export type ContinueItem =
  | {
      kind: 'read'; dramaId: number; title: string; titleZh: string | null; percent: number | null
      page: number | null; cover: boolean; at: number
    }
  | { kind: 'work'; dramaId: number; title: string; titleZh: string | null; status: string | null; mediaType: string | null; at: number }

// GET /api/library/continue rows (partly-read dramas).
interface ReadingRow extends Titled {
  drama_id: number; percent_complete: number | null; last_page: number | null
  last_accessed_at: string | null; has_cover_art: boolean
}
interface RecentRow extends Titled { id: number; status: string | null; updated_at: string | null; media_type: string | null }

/** The Continue shelf: partly-read dramas (GET /api/library/continue) and
 *  recently active dramas, newest first, one entry per drama (whichever
 *  activity is newer). */
export function continueItems(reading: ReadingRow[], recent: RecentRow[]): ContinueItem[] {
  const all: ContinueItem[] = [
    ...reading.map((h): ContinueItem => ({
      kind: 'read', dramaId: h.drama_id, title: dramaName({ ...h, id: h.drama_id }), titleZh: h.title_zh,
      percent: h.percent_complete, page: h.last_page, cover: h.has_cover_art, at: parseTime(h.last_accessed_at),
    })),
    ...recent.map((r): ContinueItem => ({
      kind: 'work', dramaId: r.id, title: dramaName(r), titleZh: r.title_zh, status: r.status,
      mediaType: r.media_type, at: parseTime(r.updated_at),
    })),
  ]
  // Stable sort: on a tie the reading entry (listed first) wins.
  all.sort((a, b) => b.at - a.at)
  const seen = new Set<number>()
  return all.filter((x) => (seen.has(x.dramaId) ? false : (seen.add(x.dramaId), true)))
}

/** How long the Library list waits before it asks: 200 ms after a search or filter change, so typing does not send a
 *  request per key; at once for the first request and for a reload, which the Continue shelf is waiting on.
 *  `lastReload` is the reload the previous request went out under (null before the first). */
export const listDelay = (lastReload: number | null, reload: number): number => (lastReload === reload ? 200 : 0)

/** "1 title" / "3 titles". */
export const countDramas = (n: number) => `${n} ${n === 1 ? 'title' : 'titles'}`

/** The search, sort and view bar has nothing to act on until the library holds a title; a filter that matches nothing keeps it so it can be cleared. */
export const hideLibraryBar = (count: number | null, filtered: boolean): boolean => count === 0 && !filtered

type Progress = { line_count?: number; translated_count?: number; page_count?: number; pages_translated?: number; status: string | null }

/** The card's progress line: "32 left" while lines wait, "412 translated" once none do; null without lines. */
export function cardProgress(d: Progress): { text: string; share: number } | null {
  // A comic being read translated counts pages; one nobody has started translating shows no bar.
  const pages = d.page_count ?? 0
  if (pages > 0 && (d.pages_translated ?? 0) > 0) {
    const done = Math.min(pages, d.pages_translated ?? 0)
    return { text: `Translated ${done.toLocaleString()} of ${pages.toLocaleString()} pages`, share: done / pages }
  }
  const total = d.line_count ?? 0
  if (total <= 0) return null
  const done = Math.min(total, d.translated_count ?? 0)
  const left = total - done
  return { text: left > 0 ? `${left.toLocaleString()} left` : `${done.toLocaleString()} translated`, share: done / total }
}

/** The card's badge for chapters a source check found; null when there are none. */
export function newChaptersText(n: number | undefined): string | null {
  if (!n || n < 1) return null
  return n === 1 ? '1 new chapter' : `${n.toLocaleString()} new chapters`
}

/** The card's badge for a comic's chapters without a read mark; null when there are none. */
export function unreadChaptersText(n: number | undefined): string | null {
  if (!n || n < 1) return null
  return n === 1 ? '1 unread chapter' : `${n.toLocaleString()} unread chapters`
}

/** The stage a card offers next: Translate while lines wait, Review once they are all done, nothing once exported. */
export function cardNext(d: Progress & { id: number }): { label: string; href: string } | null {
  const total = d.line_count ?? 0
  if (total <= 0 || d.status === 'exported') return null
  const stage = (d.translated_count ?? 0) < total ? 'translate' : 'review'
  return { label: stage === 'translate' ? 'Translate' : 'Review', href: workspaceHref(d.id, stage) }
}

/** The Library's loaded row for a title, as far as a Continue tile needs it. */
export type ShelfRow = Progress & Kinded

// Ordered like the title page's steps (Translate, then Check, then Export) because the tile and that page must name
// the same next step for the same title.
function workStep(row: ShelfRow | undefined, mediaType: string | null): 'open' | 'translate' | 'check' | 'done' {
  const total = row?.line_count ?? 0
  // A comic's work is pages, which these line counts don't describe; a title with no row (the list has not loaded
  // since the page opened, or a search or filter hid it when the page last reloaded its data) has no counts at all.
  if (!row || total <= 0 || isComicType(row.media_type) || isComicType(mediaType)) return 'open'
  if ((row.translated_count ?? 0) < total) return 'translate'
  return row.status === 'exported' ? 'done' : 'check'
}

/** Whether a tile's label needs the count of lines needing a look: only a work tile whose lines all have English and
 *  that is not exported yet. */
export const needsCheckCount = (x: ContinueItem, row: ShelfRow | undefined): boolean =>
  x.kind === 'work' && workStep(row, x.mediaType) === 'check'

/** A Continue tile's button: what it does next and the place it opens. `riskCount` is the number of lines needing a
 *  look, null while unknown (not asked yet, still loading, or the request failed). */
export function continueAction(x: ContinueItem, row: ShelfRow | undefined, riskCount: number | null): { label: string; href: string } {
  if (x.kind === 'read') {
    const verb = row ? readVerb(row) : 'Read'
    if (verb !== 'Read') return { label: verb, href: routeHref({ name: 'watch', id: x.dramaId }) }
    return {
      label: x.page && x.page > 1 ? `Read from page ${x.page}` : 'Continue reading',
      href: readHref({ id: x.dramaId, media_type: row?.media_type ?? null }),
    }
  }
  const id = x.dramaId
  switch (workStep(row, x.mediaType)) {
    case 'open':
      return { label: 'Open', href: workspaceHref(id) }
    case 'translate': {
      const left = (row?.line_count ?? 0) - (row?.translated_count ?? 0)
      return { label: `Translate ${pluralLocale(left, 'line')}`, href: workspaceHref(id, 'translate') }
    }
    case 'check': {
      // The title page's own Check button, so both name the step the same way.
      const check = checkActionLabel(riskCount)
      return check === null ? { label: 'Export', href: workspaceHref(id, 'export') } : { label: check, href: workspaceHref(id, 'review') }
    }
    case 'done':
      return readAction({ id, media_type: row?.media_type ?? null, content_mode: row?.content_mode })
  }
}

/** The server stops at its cap and says so (`more`); the count must not read as the total. */
export function lineHitCount({ count, more }: { count: number; more: boolean }): string {
  if (more) return `First ${count} matches, newest titles first. Add words to narrow the search.`
  return `${count} ${count === 1 ? 'match' : 'matches'}`
}

/** A list in select mode: Shift-click picks a range, and the browser would also mark the text between the two clicks. */
export const keepTextUnmarked = (e: { shiftKey: boolean; preventDefault: () => void }) => {
  if (e.shiftKey) e.preventDefault()
}

/** Whether Shift was held when a checkbox changed: the browser's click behind the change, from Space too, carries it. */
export const withShift = (e: { nativeEvent: Event }) => (e.nativeEvent as MouseEvent).shiftKey === true

/** Library > Show covers. Off, no cover picture is asked for: a card drops its tile and the Covers view shows letters. */
export const ShowCoversContext = createContext(true)
