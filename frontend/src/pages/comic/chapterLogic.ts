// Pure chapter helpers for the comic viewer: which pages are in the reading
// list, chapter labels and counts, and the Translate scopes. Page numbers
// here are the server's `ordinal` (1-based over every page, hidden or not).

import type { StorageLike } from '../../components/sectionStorage'
import { readPref, writePref } from '../../hooks/usePersistedState'
import type { ComicChapter, ComicPageInfo, ComicPagesResponse } from '../../types/comic'

export interface ChapterPrefs {
  // Read only the selected chapter (default: continuous across chapters).
  chapterOnly: boolean
  // Show pages marked "not part of the story".
  showHidden: boolean
}

const prefsKey = (dramaId: number) => `comic.chapters.${dramaId}`

export function loadChapterPrefs(storage: StorageLike | null, dramaId: number): ChapterPrefs {
  const raw = readPref<Record<string, unknown>>(storage, prefsKey(dramaId), {})
  return {
    chapterOnly: raw.chapterOnly === true,
    showHidden: raw.showHidden === true,
  }
}

export function saveChapterPrefs(storage: StorageLike | null, dramaId: number, prefs: ChapterPrefs): boolean {
  return writePref(storage, prefsKey(dramaId), prefs)
}

export function chapterIndex(chapters: ComicChapter[], id: string | null | undefined): number {
  return id ? chapters.findIndex((c) => c.id === id) : -1
}

/** "Chapter 12" as the source titled it, else "Chapter N"; the no-data group is "Chapter unknown". */
export function chapterLabel(chapter: ComicChapter, index: number): string {
  if (!chapter.known) return 'Chapter unknown'
  return chapter.title || `Chapter ${index + 1}`
}

/** The editor's page heading: the chapter and the page's place in it, else its place in the title. */
export function editorHeading(pages: ComicPagesResponse, info: ComicPageInfo | undefined, ordinal: number, count: number): string {
  const chapter = info?.chapter_id ? pages.chapters.find((c) => c.id === info.chapter_id) : undefined
  return chapter?.known
    ? `${chapterLabel(chapter, pages.chapters.indexOf(chapter))} · Page ${info?.chapter_page ?? ordinal} of ${chapter.page_count}`
    : `Page ${ordinal} of ${count}`
}

/** Pages of a chapter that are in the list: all of them, or without the hidden ones. */
function shownCount(chapter: ComicChapter, showHidden: boolean): number {
  return showHidden ? chapter.page_count : chapter.page_count - chapter.hidden_count
}

export function optionText(chapter: ComicChapter, index: number, showHidden: boolean): string {
  const n = shownCount(chapter, showHidden)
  // Marks sit in the text because a <select> option can hold nothing else.
  return `${chapter.read ? '✓ ' : ''}${chapterLabel(chapter, index)} (${n} ${n === 1 ? 'page' : 'pages'})${chapter.bookmarked ? ' ★' : ''}`
}

/** The next chapter not yet read: the first one after `at`, else the earliest one before it; -1 when none. */
export function nextUnread(chapters: ComicChapter[], at: number): number {
  const later = chapters.findIndex((c, i) => i > at && !c.read)
  if (later >= 0) return later
  return chapters.findIndex((c, i) => i < at && !c.read)
}

/**
 * The chapter to mark read because its last listed page is among the pages on screen; null when
 * it is read already or no chapter ends here. A two-page spread can end a chapter on its second
 * page, which is never the current page.
 */
export function finishedChapter(pages: ComicPageInfo[], chapters: ComicChapter[], onScreen: number[], visible: number[]): string | null {
  for (const n of onScreen) {
    const id = pages[n - 1]?.chapter_id
    const chapter = chapters.find((c) => c.id === id)
    if (!chapter || chapter.read) continue
    if (visible.filter((v) => pages[v - 1]?.chapter_id === id).at(-1) === n) return chapter.id
  }
  return null
}

/** The chapter list with the server's answer to a marks change laid over it. */
export function withMarks(chapters: ComicChapter[], marks: { id: string; read: boolean; bookmarked: boolean }[]): ComicChapter[] {
  const by = new Map(marks.map((m) => [m.id, m]))
  return chapters.map((c) => {
    const m = by.get(c.id)
    return m ? { ...c, read: m.read, bookmarked: m.bookmarked } : c
  })
}

/** Ordinals in the reading list, in order. Hidden pages drop out unless shown; a chapter limit keeps one chapter. */
export function visibleOrdinals(pages: ComicPageInfo[], prefs: ChapterPrefs, chapterId: string | null): number[] {
  const out: number[] = []
  pages.forEach((p, i) => {
    if (p.hidden && !prefs.showHidden) return
    if (prefs.chapterOnly && chapterId && p.chapter_id !== chapterId) return
    out.push(i + 1)
  })
  return out
}

/**
 * The listed page nearest `n`, looking in direction `dir` first. `n` itself
 * when it is listed, or when nothing is (so an empty list never moves anyone).
 */
export function snapToVisible(n: number, visible: number[], dir: 1 | -1): number {
  if (visible.length === 0 || visible.includes(n)) return n
  const after = visible.find((v) => v > n)
  const before = [...visible].reverse().find((v) => v < n)
  const pick = dir === 1 ? (after ?? before) : (before ?? after)
  return pick ?? n
}

/** Where a chapter starts in the reading list: its first listed page. */
export function chapterStart(chapter: ComicChapter, visible: number[]): number {
  const set = new Set(visible)
  for (let n = chapter.first_page; n < chapter.first_page + chapter.page_count; n++) {
    if (set.has(n)) return n
  }
  return chapter.first_page
}

interface ChapterPosition {
  // 1-based position among the chapter's listed pages, and how many there are.
  inChapter: number
  chapterTotal: number
  // Same over the whole reading list.
  overall: number
  overallTotal: number
}

export function positionOf(pages: ComicPageInfo[], current: number, visible: number[]): ChapterPosition {
  const here = pages[current - 1]?.chapter_id
  const set = new Set(visible)
  let inChapter = 0
  let chapterTotal = 0
  pages.forEach((p, i) => {
    const n = i + 1
    if (!set.has(n) || p.chapter_id !== here) return
    chapterTotal++
    if (n <= current) inChapter++
  })
  const overall = visible.filter((n) => n <= current).length
  return { inChapter, chapterTotal, overall, overallTotal: visible.length }
}

interface ScopeCount {
  // Pages the run covers (hidden pages never count).
  pages: number
  // Of those, pages with no text yet (what "Translate" does).
  todo: number
  // The ids of those pages, in reading order.
  ids: number[]
}

export interface ScopeCounts {
  chapter: (ScopeCount & { id: string; label: string }) | null
  all: ScopeCount
}

/** Page counts for the Translate scopes. `chapter` is null when there is no chapter to pick. */
export function scopeCounts(pages: ComicPageInfo[], chapters: ComicChapter[], chapterId: string | null): ScopeCounts {
  const count = (inScope: (p: ComicPageInfo) => boolean): ScopeCount => {
    const list = pages.filter((p) => !p.hidden && inScope(p))
    return { pages: list.length, todo: list.filter((p) => !p.has_regions).length, ids: list.map((p) => p.id) }
  }
  const at = chapterIndex(chapters, chapterId)
  const chapter =
    at >= 0 && chapters.length > 1
      ? { id: chapters[at].id, label: chapterLabel(chapters[at], at), ...count((p) => p.chapter_id === chapterId) }
      : null
  return { chapter, all: count(() => true) }
}

export interface ChapterRow {
  id: string
  label: string
  meta: string
  read: boolean
  bookmarked: boolean
  /** Ordinal the reader opens on: the chapter's first listed page. */
  page: number
}

/**
 * The title page's chapter list. A comic whose pages carry no chapter data has one "unknown" group, which is
 * not a list worth showing, so it returns nothing. Hidden pages are left out of every count.
 */
export function chapterRows(pages: ComicPageInfo[], chapters: ComicChapter[]): ChapterRow[] {
  if (chapters.length === 0 || (chapters.length === 1 && !chapters[0].known)) return []
  const visible = pages.map((p, i) => (p.hidden ? 0 : i + 1)).filter(Boolean)
  return chapters.map((c, i) => {
    const inChapter = pages.filter((p) => p.chapter_id === c.id && !p.hidden)
    const translated = inChapter.filter((p) => p.has_regions).length
    const n = inChapter.length
    const count = `${n} ${n === 1 ? 'page' : 'pages'}`
    return {
      id: c.id,
      label: chapterLabel(c, i),
      meta: n > 0 && translated > 0 ? `${count} · ${translated} translated` : count,
      read: c.read,
      bookmarked: c.bookmarked,
      page: chapterStart(c, visible),
    }
  })
}

/** Ids of a chapter's pages named by a range such as "1-3, 5", counted from the chapter's first page. */
export function coverPageIds(pages: ComicPageInfo[], chapterId: string, text: string): number[] {
  const wanted = new Set<number>()
  for (const part of text.replace(/;/g, ',').split(',')) {
    const m = /^\s*(\d+)\s*(?:-\s*(\d+)\s*)?$/.exec(part)
    if (!m) continue
    const low = Number(m[1])
    const high = m[2] === undefined ? low : Number(m[2])
    for (let n = low; n <= high && n <= low + 50; n++) wanted.add(n)
  }
  return pages.filter((p) => p.chapter_id === chapterId && wanted.has(p.chapter_page ?? 0)).map((p) => p.id)
}
