/*
 * Turns the user guide's markdown files into sections (one per heading) and topics (a paragraph or
 * list item that opens with a **bold label**), each with a stable id, and searches them. Pure, so the
 * app, the tests and a build step can share it.
 */

export interface GuideTopic {
  /** The section's id plus the label's slug. */
  id: string
  label: string
  /** Line range in the section's `lines`; `end` is exclusive. */
  start: number
  end: number
}

export interface GuideSection {
  /** The file's short name plus the heading's slug: "subtitles/review-queue". */
  id: string
  file: string
  title: string
  level: number
  /** The nearest heading above with a lower level, in the same file. */
  parent: string | null
  /** The text under this heading, up to the next heading of any level. */
  lines: string[]
  topics: GuideTopic[]
}

export interface GuideIndex {
  sections: GuideSection[]
  byId: Map<string, { section: GuideSection; topic: GuideTopic | null }>
}

const SLUG_MAX = 60
/** What a link may carry as a guide id; anything else is dropped by the router. */
export const GUIDE_ID = /^[a-z0-9]+(?:[/-][a-z0-9]+)*$/
export const HELP_QUERY_MAX = 200
export const GUIDE_ID_MAX = 200

const fold = (s: string): string => s.normalize('NFKC').toLowerCase()
const oneLine = (s: string): string => s.replace(/\s+/g, ' ').trim()

export function slug(text: string): string {
  const s = fold(text).replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, SLUG_MAX).replace(/-+$/, '')
  // A label with no Latin letters or digits still needs an id.
  return s || 'topic'
}

/** "docs/user-guide-library.md" -> "library"; the hub page "user-guide.md" -> "guide". */
export function fileKey(path: string): string {
  const name = path.replace(/^.*\//, '').replace(/\.md$/, '')
  return name === 'user-guide' ? 'guide' : name.replace(/^user-guide-/, '')
}

const FENCE = /^\s*(```|~~~)/
const HEADING = /^(#{1,6})\s+(.+?)\s*#*$/
const LIST_ITEM = /^(?:[-*]|\d+\.)\s+/
const LABEL = /^(?:(?:[-*]|\d+\.)\s+)?\*\*([^*]+)\*\*/

function unique(id: string, seen: Set<string>): string {
  let out = id
  for (let n = 2; seen.has(out); n += 1) out = `${id}-${n}`
  seen.add(out)
  return out
}

/** Marks which lines sit inside a fenced code block (the fence lines included). */
function fencedLines(lines: readonly string[]): boolean[] {
  let open = false
  return lines.map((line) => {
    if (FENCE.test(line)) {
      open = !open
      return true
    }
    return open
  })
}

function topicsOf(sectionId: string, lines: readonly string[], seen: Set<string>): GuideTopic[] {
  const fenced = fencedLines(lines)
  const topics: GuideTopic[] = []
  // Only unindented blocks start a topic: a labelled item nested in another belongs to it.
  const startsBlock = (i: number) => !fenced[i] && lines[i] !== '' && !/^\s/.test(lines[i])
  for (let i = 0; i < lines.length; i += 1) {
    // A wrapped paragraph line can open with bold text too; a label opens a paragraph or a list item.
    if (!startsBlock(i) || !(i === 0 || lines[i - 1] === '' || LIST_ITEM.test(lines[i]))) continue
    const m = LABEL.exec(lines[i])
    if (!m) continue
    const inList = LIST_ITEM.test(lines[i])
    let end = i + 1
    for (; end < lines.length; end += 1) {
      if (!startsBlock(end)) continue
      const item = LIST_ITEM.test(lines[end])
      // A list item ends at its next sibling; any topic ends at the next paragraph, and a paragraph topic keeps the list under it.
      if ((item && inList) || (lines[end - 1] === '' && (!item || inList))) break
    }
    while (end > i + 1 && lines[end - 1] === '') end -= 1
    const label = m[1].trim().replace(/[.:,;]+$/, '')
    topics.push({ id: unique(`${sectionId}/${slug(label)}`, seen), label, start: i, end })
    i = end - 1
  }
  return topics
}

/** `files` maps a path (any folder) to the file's markdown; the hub page's sections come first, then each file's in name order. */
export function parseGuide(files: Record<string, string>): GuideIndex {
  const sections: GuideSection[] = []
  const seen = new Set<string>()
  const order = (path: string) => (fileKey(path) === 'guide' ? '' : fileKey(path))
  for (const path of Object.keys(files).sort((a, b) => order(a).localeCompare(order(b)))) {
    const file = fileKey(path)
    const lines = files[path].replace(/\r\n?/g, '\n').split('\n')
    const fenced = fencedLines(lines)
    const open: GuideSection[] = []
    let current: GuideSection | null = null
    for (let i = 0; i < lines.length; i += 1) {
      const m = fenced[i] ? null : HEADING.exec(lines[i])
      if (!m) {
        current?.lines.push(lines[i])
        continue
      }
      const level = m[1].length
      while (open.length && open[open.length - 1].level >= level) open.pop()
      current = {
        id: unique(`${file}/${slug(m[2])}`, seen),
        file,
        title: m[2].replace(/`/g, ''),
        level,
        parent: open.length ? open[open.length - 1].id : null,
        lines: [],
        topics: [],
      }
      open.push(current)
      sections.push(current)
    }
  }
  const byId: GuideIndex['byId'] = new Map()
  for (const section of sections) {
    while (section.lines.length && section.lines[section.lines.length - 1] === '') section.lines.pop()
    while (section.lines.length && section.lines[0] === '') section.lines.shift()
    section.topics = topicsOf(section.id, section.lines, seen)
    byId.set(section.id, { section, topic: null })
    for (const topic of section.topics) byId.set(topic.id, { section, topic })
  }
  return { sections, byId }
}

/** The section's parents, nearest first. */
export function ancestors(index: GuideIndex, section: GuideSection): GuideSection[] {
  const out: GuideSection[] = []
  for (let id = section.parent; id; ) {
    const parent = index.byId.get(id)?.section
    if (!parent) break
    out.push(parent)
    id = parent.parent
  }
  return out
}

export interface GuideHit {
  id: string
  label: string
  /** The section a topic sits in; null for a section hit. */
  within: string | null
}

// Words of a question that say nothing about its subject: "how do I change the font" searches "change font".
const STOP_WORDS = new Set(
  'a an and are can could do does for how i in is it my of on or should the there to what when where which why with you'.split(' '),
)

/** The words a question is searched by, folded like the palette's (NFKC, lower case). */
export function questionWords(query: string): string[] {
  return fold(query).split(/[\s?!.,;:]+/).filter((w) => w && !STOP_WORDS.has(w))
}

interface SearchEntry extends GuideHit {
  foldedLabel: string
  foldedText: string
}

const searchEntries = new WeakMap<GuideIndex, SearchEntry[]>()

function entriesOf(index: GuideIndex): SearchEntry[] {
  let entries = searchEntries.get(index)
  if (!entries) {
    entries = index.sections.flatMap((s) => [
      { id: s.id, label: s.title, within: null, foldedLabel: fold(s.title), foldedText: oneLine(fold(s.lines.join('\n'))) },
      ...s.topics.map((t) => ({
        id: t.id, label: t.label, within: s.title, foldedLabel: fold(t.label), foldedText: oneLine(fold(s.lines.slice(t.start, t.end).join('\n'))),
      })),
    ])
    searchEntries.set(index, entries)
  }
  return entries
}

// Lower is better, as in the palette: label prefix, a word start in the label, anywhere in the label, then the text.
function wordScore(entry: SearchEntry, word: string): number | null {
  const at = entry.foldedLabel.indexOf(word)
  if (at === 0) return 0
  if (at > 0) return /[\s\p{P}]/u.test(entry.foldedLabel[at - 1]) ? 1 : 2
  // A section's text holds its topics' text too, so the topic is the closer answer.
  if (entry.foldedText.includes(word)) return entry.within === null ? 5 : 4
  return null
}

// More than a word costs anywhere in the text, so a part that lacks one ranks below an equal part that has it.
const MISSING_WORD = 7
// Per word. Without it, a part with one typed word in its label would pass the part that explains the whole name.
const PHRASE_BONUS = 2

/**
 * Sections and topics that hold at least half the words of the question, best first: those with the whole
 * phrase or with words in their label lead, and each missing word counts against a part. A plural also matches
 * its singular ("subtitles" finds "subtitle"). `visible` drops the ids this person is not shown.
 */
export function searchGuide(index: GuideIndex, query: string, visible: (id: string) => boolean = () => true): GuideHit[] {
  const words = questionWords(query)
  if (words.length === 0) return []
  const phrase = oneLine(fold(query)).replace(/[\s?!.,;:]+$/, '')
  const scored: { entry: SearchEntry; score: number; at: number }[] = []
  entriesOf(index).forEach((entry, at) => {
    let score = 0
    let missing = 0
    for (const word of words) {
      const singular = word.length > 3 && word.endsWith('s') ? word.slice(0, -1) : word
      const s = wordScore(entry, word) ?? (singular === word ? null : wordScore(entry, singular))
      if (s === null) missing += 1
      score += s ?? MISSING_WORD
    }
    if (missing * 2 > words.length || !visible(entry.id)) return
    if (words.length > 1 && (entry.foldedLabel.includes(phrase) || entry.foldedText.includes(phrase))) score -= PHRASE_BONUS * words.length
    scored.push({ entry, score, at })
  })
  return scored
    .sort((a, b) => a.score - b.score || a.at - b.at)
    .map(({ entry }) => ({ id: entry.id, label: entry.label, within: entry.within }))
}
