/*
 * The user guide as the app ships it: the markdown under docs/ is bundled as text at build time, so
 * Help works with no network, and parsed once on first use. Import this lazily; it carries the whole guide.
 */
import { parseGuide, type GuideIndex } from './guideParse'

const files = import.meta.glob<string>('../../../docs/user-guide*.md', { query: '?raw', import: 'default', eager: true })

let index: GuideIndex | null = null

export function guideIndex(): GuideIndex {
  index ??= parseGuide(files)
  return index
}
