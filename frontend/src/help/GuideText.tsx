/** Draws guide markdown as React elements (paragraphs, lists, code, tables, bold); see guideBlocks.ts. */
import { Fragment, type ReactNode } from 'react'

import { parseBlocks, parseInline, type Block, type Inline } from './guideBlocks'

type LinkFor = (target: string) => string | null

function spans(nodes: Inline[]): ReactNode {
  return nodes.map((n, i) => {
    if (n.kind === 'text') return <Fragment key={i}>{n.text}</Fragment>
    if (n.kind === 'code') return <code key={i}>{n.text}</code>
    if (n.kind === 'bold') return <strong key={i}>{spans(n.children)}</strong>
    // Only another part of the guide is linked, which is an address inside the app.
    return <a key={i} href={n.href}>{spans(n.children)}</a>
  })
}

function blocks(list: Block[], link: LinkFor, tight = false): ReactNode {
  return list.map((b, i) => {
    if (b.kind === 'paragraph') {
      const text = spans(parseInline(b.text, link))
      // A list item's opening line reads as the item itself, not as a paragraph inside it.
      return tight && i === 0 ? <Fragment key={i}>{text}</Fragment> : <p key={i}>{text}</p>
    }
    if (b.kind === 'code') return <pre key={i} className="help-code" tabIndex={0}><code>{b.text}</code></pre>
    if (b.kind === 'table') {
      return (
        <div key={i} className="table-scroll" tabIndex={0} role="group" aria-label="Table">
          <table>
            <thead><tr>{b.head.map((c, at) => <th key={at} scope="col">{spans(parseInline(c, link))}</th>)}</tr></thead>
            <tbody>{b.rows.map((r, at) => <tr key={at}>{r.map((c, col) => <td key={col}>{spans(parseInline(c, link))}</td>)}</tr>)}</tbody>
          </table>
        </div>
      )
    }
    const items = b.items.map((item, at) => <li key={at}>{blocks(item, link, true)}</li>)
    return b.ordered ? <ol key={i} start={b.start}>{items}</ol> : <ul key={i}>{items}</ul>
  })
}

export function GuideText({ lines, link }: { lines: readonly string[]; link: LinkFor }) {
  return <>{blocks(parseBlocks(lines), link)}</>
}
