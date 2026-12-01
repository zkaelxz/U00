import { isMarked, isRead, type SeriesReads } from './phoneReads'

export interface ChapterView { onlyUnread: boolean; onlyMarked: boolean; flip: boolean }
export const DEFAULT_CHAPTER_VIEW: ChapterView = { onlyUnread: false, onlyMarked: false, flip: false }

/** The chapters to list, each with its place in the full list (the reader and Resume count from the full list). */
export function applyChapterView<T extends { url: string }>(chapters: T[], reads: SeriesReads | undefined, view: ChapterView): { chapter: T; index: number }[] {
  const rows = chapters
    .map((chapter, index) => ({ chapter, index }))
    .filter(({ chapter }) => (!view.onlyUnread || !isRead(reads, chapter.url)) && (!view.onlyMarked || isMarked(reads, chapter.url)))
  return view.flip ? rows.reverse() : rows
}
