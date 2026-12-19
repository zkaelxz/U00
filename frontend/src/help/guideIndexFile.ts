/*
 * The guide as the server reads it: one entry per section opening and per topic, with its text and
 * its tags already worked out. The build writes this as guide-index.json beside the app, so the
 * server never takes guide text from a browser. Imports carry their extension because the build
 * config loads this file with Node's resolution.
 */
import { ancestors, parseGuide } from './guideParse.ts'
import { GUIDE_TAGS } from './guideTags.ts'

export const GUIDE_INDEX_FILE = 'guide-index.json'

interface GuideIndexEntry {
  /** A guide id, the same one the app's links and screen map use. */
  id: string
  title: string
  /** The section a topic sits in, or the chapter above a section; empty at the top. */
  within: string
  pc_only: boolean
  features: string[]
  text: string
}

const IMAGE_ONLY = /^!\[[^\]]*\]\([^)]*\)$/
const textOf = (lines: readonly string[]): string => lines.filter((l) => !IMAGE_ONLY.test(l.trim())).join('\n').trim()

export function buildGuideIndexFile(files: Record<string, string>): string {
  const index = parseGuide(files)
  const entries: GuideIndexEntry[] = []
  for (const section of index.sections) {
    const above = [section, ...ancestors(index, section)]
    const tagsOf = (id: string) => [id, ...above.map((s) => s.id)].map((each) => GUIDE_TAGS[each]).filter((t) => t !== undefined)
    const entry = (id: string, title: string, within: string, lines: readonly string[]) => {
      const tags = tagsOf(id)
      const text = textOf(lines)
      if (!text) return
      entries.push({
        id, title, within,
        pc_only: tags.some((t) => t.pcOnly === true),
        features: [...new Set(tags.flatMap((t) => (t.feature ? [t.feature] : [])))],
        text,
      })
    }
    entry(section.id, section.title, above[1]?.title ?? '', section.lines.slice(0, section.topics[0]?.start ?? section.lines.length))
    section.topics.forEach((t, at) => entry(t.id, t.label, section.title, section.lines.slice(t.start, section.topics[at + 1]?.start ?? section.lines.length)))
  }
  return JSON.stringify({ version: 1, entries })
}
