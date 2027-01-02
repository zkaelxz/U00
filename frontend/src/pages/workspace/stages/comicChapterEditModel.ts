import type { TitleRestructureChapter } from '../../../types/titleRestructure'
import { plural } from '../../../labels'

/** The ids with the one at `index` moved one place earlier (-1) or later (+1); unchanged at the ends. */
export function moveChapter(ids: string[], index: number, by: -1 | 1): string[] {
  const to = index + by
  if (index < 0 || to < 0 || to >= ids.length) return ids
  const next = [...ids]
  ;[next[index], next[to]] = [next[to], next[index]]
  return next
}

/** The first number in a chapter's name ("Chapter 12.5" is 12.5), or null. */
function numberOf(title: string): number | null {
  const m = /\d+(?:\.\d+)?/.exec(title)
  return m ? Number(m[0]) : null
}

/** The ids ordered by chapter number (ties keep their order), or null when a chapter has no number in its name,
 *  so nothing is guessed. */
export function sortedByNumber(chapters: TitleRestructureChapter[]): string[] | null {
  const keyed = chapters.map((c, i) => ({ id: c.id, n: numberOf(c.title), i }))
  if (keyed.some((k) => k.n === null)) return null
  return keyed.sort((a, b) => (a.n as number) - (b.n as number) || a.i - b.i).map((k) => k.id)
}

export function deleteQuestion(c: Pick<TitleRestructureChapter, 'title' | 'pages'>): string {
  return (
    `Delete “${c.title}” (${plural(c.pages ?? 0, 'page')})? Its pages, text regions and finished English ` +
    'pictures leave this title, and its read and bookmark marks go. A saved copy is kept on the PC.'
  )
}
