// Test-only: a DOM stand-in (only what React DOM touches in our mounts), because the suite runs in Node
// with no DOM library. Install it before React DOM is imported.

import { vi } from 'vitest'

class FakeNode {
  childNodes: FakeNode[] = []
  parentNode: FakeNode | null = null
  nodeValue: string | null = null
  nodeType: number
  nodeName: string
  ownerDocument: FakeDocument | null
  constructor(nodeType: number, nodeName: string, ownerDocument: FakeDocument | null) {
    this.nodeType = nodeType
    this.nodeName = nodeName
    this.ownerDocument = ownerDocument
  }
  get firstChild() { return this.childNodes[0] ?? null }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] ?? null }
  get nextSibling(): FakeNode | null {
    const sibs = this.parentNode?.childNodes ?? []
    return sibs[sibs.indexOf(this) + 1] ?? null
  }
  get textContent(): string {
    return this.nodeType === 3 ? (this.nodeValue ?? '') : this.childNodes.map((c) => c.textContent).join('')
  }
  set textContent(v: string) {
    for (const c of this.childNodes) c.parentNode = null
    this.childNodes = []
    if (v) this.appendChild(this.ownerDocument!.createTextNode(v))
  }
  appendChild(c: FakeNode) { return this.insertBefore(c, null) }
  insertBefore(c: FakeNode, ref: FakeNode | null) {
    c.parentNode?.removeChild(c)
    const i = ref ? this.childNodes.indexOf(ref) : -1
    if (i < 0) this.childNodes.push(c)
    else this.childNodes.splice(i, 0, c)
    c.parentNode = this
    return c
  }
  removeChild(c: FakeNode) {
    this.childNodes = this.childNodes.filter((n) => n !== c)
    c.parentNode = null
    return c
  }
  addEventListener() {}
  removeEventListener() {}
}

export class FakeElement extends FakeNode {
  attributes = new Map<string, string>()
  style: Record<string, string> = {}
  namespaceURI = 'http://www.w3.org/1999/xhtml'
  value = ''
  constructor(tag: string, doc: FakeDocument | null) { super(1, tag.toUpperCase(), doc) }
  get tagName() { return this.nodeName }
  // React sets which <option> of a controlled <select> is selected through this list.
  get options(): FakeElement[] {
    const inside = (n: FakeNode): FakeElement[] => n.childNodes.flatMap((c) => (c.nodeName === 'OPTION' ? [c as FakeElement] : inside(c)))
    return inside(this)
  }
  setAttribute(k: string, v: unknown) { this.attributes.set(k, String(v)) }
  getAttribute(k: string) { return this.attributes.get(k) ?? null }
  hasAttribute(k: string) { return this.attributes.has(k) }
  removeAttribute(k: string) { this.attributes.delete(k) }
  focus() {}
  find(test: (e: FakeElement) => boolean): FakeElement | null {
    for (const c of this.childNodes) {
      if (!(c instanceof FakeElement)) continue
      if (test(c)) return c
      const hit = c.find(test)
      if (hit) return hit
    }
    return null
  }
}

export class FakeDocument extends FakeNode {
  body: FakeElement
  documentElement: FakeElement
  defaultView: unknown = null
  constructor() {
    super(9, '#document', null)
    this.documentElement = this.appendChild(new FakeElement('html', this)) as FakeElement
    this.body = this.documentElement.appendChild(new FakeElement('body', this)) as FakeElement
  }
  get activeElement() { return this.body }
  createElement(tag: string) { return new FakeElement(tag, this) }
  createElementNS(_ns: string, tag: string) { return new FakeElement(tag, this) }
  createTextNode(text: string) {
    const t = new FakeNode(3, '#text', this)
    t.nodeValue = text
    return t
  }
}

export const propsOf = (el: FakeElement | null) => {
  const key = Object.keys(el ?? {}).find((k) => k.startsWith('__reactProps$'))
  if (!el || !key) throw new Error('not rendered by React')
  return (el as unknown as Record<string, Record<string, (...a: unknown[]) => void> & { value?: string }>)[key]
}

/** Stubs window/document globals; `stored` backs localStorage. Undo with vi.unstubAllGlobals. */
export function installFakeDom() {
  const stored = new Map<string, string>()
  const localStorage = {
    get length() { return stored.size },
    key: (i: number) => [...stored.keys()][i] ?? null,
    getItem: (k: string) => stored.get(k) ?? null,
    setItem: (k: string, v: string) => { stored.set(k, v) },
    removeItem: (k: string) => { stored.delete(k) },
  }
  const doc = new FakeDocument()
  const win = {
    document: doc, localStorage, location: { hash: '' }, HTMLIFrameElement: class {},
    addEventListener() {}, removeEventListener() {},
  }
  doc.defaultView = win
  vi.stubGlobal('window', win)
  vi.stubGlobal('document', doc)
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  return { doc, win, stored }
}
