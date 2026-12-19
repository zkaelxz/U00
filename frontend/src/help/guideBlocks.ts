/*
 * The small part of markdown the user guide is written in, parsed into blocks and inline spans for
 * GuideText to draw as React elements. Nothing here produces HTML, so guide text can never inject any.
 */

export type Inline =
  | { kind: 'text'; text: string }
  | { kind: 'code'; text: string }
  | { kind: 'bold'; children: Inline[] }
  | { kind: 'link'; href: string; children: Inline[] }

export type Block =
  | { kind: 'paragraph'; text: string }
  | { kind: 'code'; text: string }
  | { kind: 'list'; ordered: boolean; start: number; items: Block[][] }
  | { kind: 'table'; head: string[]; rows: string[][] }

const FENCE = /^\s*(```|~~~)/
const ITEM = /^(\s*)([-*]|(\d+)\.)\s+(.*)$/
const IMAGE_ONLY = /^!\[[^\]]*\]\([^)]*\)$/

const indentOf = (line: string): number => line.length - line.trimStart().length

const cells = (row: string): string[] => row.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim())

export function parseBlocks(lines: readonly string[]): Block[] {
  const blocks: Block[] = []
  let i = 0
  while (i < lines.length) {
    const line = lines[i]
    if (line.trim() === '') {
      i += 1
    } else if (FENCE.test(line)) {
      const indent = indentOf(line)
      const body: string[] = []
      for (i += 1; i < lines.length && !FENCE.test(lines[i]); i += 1) body.push(lines[i].slice(Math.min(indent, indentOf(lines[i]))))
      i += 1
      blocks.push({ kind: 'code', text: body.join('\n') })
    } else if (line.trimStart().startsWith('|')) {
      const rows: string[][] = []
      for (; i < lines.length && lines[i].trimStart().startsWith('|'); i += 1) rows.push(cells(lines[i]))
      // The second row of a table is its "|---|---|" rule.
      const body = rows.slice(1).filter((r) => !r.every((c) => /^:?-+:?$/.test(c)))
      blocks.push({ kind: 'table', head: rows[0], rows: body })
    } else if (ITEM.test(line)) {
      const first = ITEM.exec(line)!
      const indent = first[1].length
      const ordered = first[3] !== undefined
      const items: Block[][] = []
      while (i < lines.length) {
        const m = ITEM.exec(lines[i])
        if (!m || m[1].length !== indent || (m[3] !== undefined) !== ordered) break
        const body = [m[4]]
        for (i += 1; i < lines.length; i += 1) {
          const next = lines[i]
          // The item keeps deeper lines, and a blank line only when something deeper follows it.
          if (next.trim() === '' ? !(i + 1 < lines.length && lines[i + 1].trim() !== '' && indentOf(lines[i + 1]) > indent) : indentOf(next) <= indent) break
          body.push(next)
        }
        const inner = Math.min(...body.slice(1).filter((l) => l.trim() !== '').map(indentOf), Infinity)
        items.push(parseBlocks(body.map((l, at) => (at === 0 || !Number.isFinite(inner) ? l : l.slice(Math.min(inner, indentOf(l)))))))
        while (i < lines.length && lines[i].trim() === '' && i + 1 < lines.length && ITEM.exec(lines[i + 1])?.[1].length === indent) i += 1
      }
      blocks.push({ kind: 'list', ordered, start: ordered ? Number(first[3]) : 1, items })
    } else {
      const text: string[] = []
      for (; i < lines.length && lines[i].trim() !== '' && !FENCE.test(lines[i]) && !ITEM.test(lines[i]) && !lines[i].trimStart().startsWith('|'); i += 1) text.push(lines[i].trim())
      // The guide's pictures are not shipped with the app.
      const kept = text.filter((l) => !IMAGE_ONLY.test(l)).join(' ')
      if (kept) blocks.push({ kind: 'paragraph', text: kept })
    }
  }
  return blocks
}

const SPAN = /`([^`]+)`|\*\*(.+?)\*\*|(!?)\[([^\]]*)\]\(([^)\s]*)\)|<(https?:\/\/[^>\s]+)>/g

/** `link` turns a link's target into an href the app may follow, or null to keep only its words. */
export function parseInline(text: string, link: (target: string) => string | null): Inline[] {
  const out: Inline[] = []
  let last = 0
  const plain = (s: string) => s && out.push({ kind: 'text', text: s })
  for (const m of text.matchAll(SPAN)) {
    plain(text.slice(last, m.index))
    last = m.index + m[0].length
    if (m[1] !== undefined) out.push({ kind: 'code', text: m[1] })
    else if (m[2] !== undefined) out.push({ kind: 'bold', children: parseInline(m[2], link) })
    else if (m[6] !== undefined) plain(m[6])
    else if (!m[3]) {
      const href = link(m[5])
      const children = parseInline(m[4], link)
      if (href) out.push({ kind: 'link', href, children })
      else out.push(...children)
    }
  }
  plain(text.slice(last))
  return out
}
