// Finds the text left as drawn under a tap, and keeps the English already asked for.

/** The smallest marked box under a tap, so a sign inside a large title is still reachable. */
export function leftTextAt(root: HTMLElement | null, at: { x: number; y: number }): { pageId: number; idx: number } | null {
  let best: { area: number; key: string } | null = null
  for (const el of root?.querySelectorAll<HTMLElement>('[data-left-text]') ?? []) {
    const r = el.getBoundingClientRect()
    const area = r.width * r.height
    if (at.x < r.left || at.x > r.right || at.y < r.top || at.y > r.bottom || (best && best.area <= area)) continue
    best = { area, key: el.dataset.leftText ?? '' }
  }
  if (!best) return null
  const [pageId, idx] = best.key.split(':').map(Number)
  return { pageId, idx }
}

// Each answer is a paid call, so the same words are asked for once per visit.
const asked = new Map<string, Promise<string>>()

export function englishFor(text: string, language: string, translate: (text: string) => Promise<string>): Promise<string> {
  const key = `${language}:${text}`
  const known = asked.get(key)
  if (known) return known
  const answer = translate(text)
  asked.set(key, answer)
  // A failure is forgotten, so tapping again tries again.
  answer.catch(() => asked.delete(key))
  return answer
}
