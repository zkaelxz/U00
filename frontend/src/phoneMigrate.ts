/*
 * Moves a series tracked on this phone to another phone-only site. Baihe can't search those sites, so the person opens
 * the series there themselves. What was read and bookmarked follows chapter by chapter: the PC pairs the titles of the
 * two lists. Nothing is deleted: the old series keeps its marks and is tagged with where it went.
 */
import { matchChapters } from './api/sources'
import { listStep, type PhoneChapter } from './phoneList'
import { changeReads, loadReads, readsOf, type PhoneReads, type SeriesReads } from './phoneReads'
import { readCachedSeries } from './phoneSeriesCache'
import { changeTracked, noteGone, track, untrack, type TrackedPhoneSeries } from './phoneTracked'

/** The open series a tracked one moves to. */
export type PhoneTarget = Pick<TrackedPhoneSeries, 'url' | 'title' | 'cover' | 'site' | 'known'>

export type PhoneReview = {
  // The chapters both sites list and the ones only one does; null when this phone no longer has the old list.
  lists: { matched: PhoneChapter[]; only_old: PhoneChapter[]; new: PhoneChapter[] } | null
  /** Old chapter address to the new one. */
  pairs: Map<string, string>
  read: { total: number; carried: number }
  marked: { total: number; carried: number }
}

export type Carry = {
  pairs: Map<string, string>
  /** The chapters the person says they have read, for when none of those marked as read could be paired. */
  upTo?: PhoneChapter[]
}

const UNDO_MS = 30 * 24 * 3600 * 1000
// What POST /chapters/match takes.
const MAX_CHAPTERS = 5000
const MAX_TITLE = 300

const titles = (chapters: PhoneChapter[]) => chapters.slice(0, MAX_CHAPTERS).map((c) => c.title.slice(0, MAX_TITLE))

/** The chapters first to last; sites list them either way round. */
export const readingOrder = (chapters: PhoneChapter[]): PhoneChapter[] => (listStep(chapters) < 0 ? [...chapters].reverse() : chapters)

/** How many of these chapters, first to last, are read when `read` of the series' `known` ones are. */
export function readOfThese(read: number, chapters: PhoneChapter[], known: number): number {
  // A long list may be only partly loaded, and one that starts at the newest is then missing the oldest.
  const missing = listStep(chapters) < 0 ? known - chapters.length : 0
  return Math.min(Math.max(read - missing, 0), chapters.length)
}

/** Compares a tracked series with the chapters of the open one. The old list is the one kept from its last opening. */
export async function comparePhone(from: string, fresh: PhoneChapter[]): Promise<PhoneReview> {
  const old = (await readCachedSeries(from))?.series.chapters ?? []
  const match = old.length > 0 ? await matchChapters(titles(old), titles(fresh)) : null
  const pairs = new Map(match?.pairs.map(([o, n]) => [old[o].url, fresh[n].url]))
  const mine = readsOf(loadReads(), from)
  const count = (marks: Record<string, unknown> = {}) => {
    const urls = Object.keys(marks)
    return { total: urls.length, carried: urls.filter((u) => pairs.has(u)).length }
  }
  const paired = new Set(pairs.values())
  return {
    lists: match && { matched: old.filter((c) => pairs.has(c.url)), only_old: old.filter((c) => !pairs.has(c.url)), new: fresh.filter((c) => !paired.has(c.url)) },
    pairs, read: count(mine.read), marked: count(mine.marked),
  }
}

/** The new address of the chapter last opened, '' when it has none. */
const placeOf = (last: string, { pairs, upTo }: Carry): string => (upTo ? upTo.at(-1)?.url : pairs.get(last)) ?? ''

function marksOf(old: SeriesReads, { pairs, upTo }: Carry, now: number): Pick<SeriesReads, 'read' | 'marked'> {
  const along = <T,>(marks: Record<string, T> = {}) => Object.fromEntries(
    Object.entries(marks).flatMap(([url, mark]): [string, T][] => {
      const to = pairs.get(url)
      return to ? [[to, mark]] : []
    }),
  )
  return { read: upTo ? Object.fromEntries(upTo.map((c) => [c.url, now])) : along(old.read), marked: along(old.marked) }
}

/** Tracks the open series in place of `from`, with what was read of it. */
export function movePhoneSeries(from: TrackedPhoneSeries, to: PhoneTarget, carry: Carry, now = Date.now()): void {
  noteGone(from.url, now)
  changeTracked((list) => track(untrack(list, from.url), { ...to, lastRead: placeOf(from.lastRead, carry) }, now))
  changeReads((all) => {
    const old = readsOf(all, from.url)
    const have = all[to.url]
    const came = marksOf(old, carry, now)
    const last = placeOf(old.last, carry)
    // A chapter opened on the new site since is the newer place.
    const place = have && have.lastAt > old.lastAt
      ? { last: have.last, lastAt: have.lastAt, info: have.info }
      : { last, lastAt: old.lastAt, info: { title: to.title, cover: to.cover, site: to.site, chapter: last } }
    return {
      ...all,
      [to.url]: { ...place, read: { ...came.read, ...have?.read }, marked: { ...came.marked, ...have?.marked }, at: now },
      [from.url]: {
        ...old,
        // An undo tracks the series again from these; one never opened had none.
        info: { title: from.title, cover: from.cover, site: from.site, chapter: old.last },
        known: from.known,
        movedTo: to.url,
        // The PC forgets the marks of a series stopped at or after they last changed.
        at: now + 1,
      },
    }
  })
}

/** The series that was moved to this address, while the move can still be undone. */
export function movedFrom(all: PhoneReads, url: string, now = Date.now()): { url: string; title: string; site: string } | null {
  // Moved on since: that move is undone first.
  if (all[url]?.movedTo) return null
  const [last] = Object.entries(all)
    .flatMap(([from, r]) => (r.movedTo === url && r.info && now - (r.at ?? 0) < UNDO_MS ? [{ url: from, title: r.info.title, site: r.info.site.name, at: r.at ?? 0 }] : []))
    .sort((a, b) => b.at - a.at)
  return last ?? null
}

/** Tracks the old series again in place of the one it was moved to, which keeps its marks. */
export function undoPhoneMove(from: string, to: string, now = Date.now()): void {
  const { info, known = 0, last } = readsOf(loadReads(), from)
  if (!info) return
  noteGone(to, now)
  changeTracked((list) => track(untrack(list, to), { url: from, title: info.title, cover: info.cover, site: info.site, known, lastRead: last }, now))
  changeReads((all) => {
    const [old, here] = [readsOf(all, from), readsOf(all, to)]
    return {
      ...all,
      [from]: { ...old, movedTo: undefined, at: now },
      // With nothing opened there since the move, Recently read goes back to the old one alone. `at` is as in a move.
      // A place without a time is what a sync takes for an undone move, so there has to be a place.
      [to]: { ...here, last: here.last || to, lastAt: here.lastAt === old.lastAt ? 0 : here.lastAt, at: now + 1 },
    }
  })
}
