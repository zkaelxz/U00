// Which page the proofreader should open after this one.
export interface PageMark { id: number; checked?: boolean }

/** The 1-based ordinal of the next unchecked page after `ordinal`, wrapping round; null when all are checked. */
export function nextUnchecked(pages: PageMark[], ordinal: number): number | null {
  for (let step = 1; step <= pages.length; step += 1) {
    const at = (ordinal - 1 + step) % pages.length
    if (!pages[at].checked) return at + 1
  }
  return null
}
